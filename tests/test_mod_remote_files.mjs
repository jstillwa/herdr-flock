import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { resetHerdrTestEnv } from "./_herdr_loader.mjs";
import { collectText, findById, renderWithGuard } from "./_mod_test_helpers.mjs";

const pathsMod = await import("../herdr/mods/remote-files/paths.js");
const linkMod = await import("../herdr/mods/remote-files/link.js");
const transferMod = await import("../herdr/mods/remote-files/transfer.js");
const RemoteFilesView = (await import("../herdr/mods/remote-files/main.js")).default;

function collectAllClickables(node, out = []) {
  if (!node || typeof node !== "object") return out;
  if (node._handlers?.click) out.push(node);
  for (const child of node._children || []) collectAllClickables(child, out);
  return out;
}

function getTooltip(node) {
  for (const [name, args] of node._calls || []) {
    if (name === "tooltip") return args[0];
  }
  return "";
}

function findPopupScrollHeight(node, id) {
  const el = findById(node, id);
  if (!el) return null;
  for (const [name, args] of el._calls || []) {
    if (name === "h") return args[0];
  }
  return null;
}

test("1. handleLink passes local/url links and opens remote-files window for remote file links", async () => {
  const env = resetHerdrTestEnv();

  assert.equal(
    await linkMod.handleLink({
      link: { kind: "file", raw: "/tmp/local.md", path: "/tmp/local.md" },
      source: { terminal: "t1", machine: null, cwd: "/tmp", pane: "p1", tab: "tab1", space: "sp1" },
    }),
    "pass",
  );
  assert.equal(env.openOverlayCalls.length, 0);

  assert.equal(
    await linkMod.handleLink({
      link: { kind: "url", raw: "https://example.com", url: "https://example.com" },
      source: { terminal: "dev/t1", machine: "dev-box-01", cwd: "/srv", pane: null, tab: "tab1", space: "sp1" },
    }),
    "pass",
  );
  assert.equal(
    await linkMod.handleLink({
      link: { kind: "file", raw: "/etc/hosts", path: null },
      source: { terminal: "bad/t1", machine: "-bad", cwd: "/tmp", pane: null, tab: "tab1", space: "sp1" },
    }),
    "pass",
  );

  const res = await linkMod.handleLink({
    link: { kind: "file", raw: "./docs/README.md:42:7", path: null, line: 42, column: 7 },
    source: { terminal: "dev/t1", machine: "dev-box-01", cwd: "/srv/app", pane: null, tab: "tab1", space: "sp1" },
  });
  assert.equal(res, "handled");
  assert.equal(env.openOverlayCalls.length, 1);
  const ov = env.openOverlayCalls[0];
  assert.equal(ov.mod, "remote-files");
  assert.equal(ov.kind, "window");
  assert.equal(ov.key, "remote-files");
  assert.equal(ov.props.machine, "dev-box-01");
  assert.equal(ov.props.path, "/srv/app/docs/README.md");
  assert.equal(ov.props.line, 42);
  assert.equal(ov.props.column, 7);

  // file:// URI decoding and #L anchor + tilde preservation
  const uriRes = pathsMod.resolveRemoteLinkPath(
    { kind: "file", raw: "file://dev-box-01/srv/my%20dir/spec.md", path: null },
    { cwd: "/srv" },
  );
  assert.equal(uriRes.path, "/srv/my dir/spec.md");

  const hashRes = pathsMod.resolveRemoteLinkPath(
    { kind: "file", raw: "~/notes/todo.txt#L12-L20", path: null, line: 12 },
    { cwd: "/srv" },
  );
  assert.equal(hashRes.path, "~/notes/todo.txt");
  assert.equal(hashRes.line, 12);
});

test(
  "2. Real POSIX /bin/sh stat & listing handle spaces, quotes, and chunked binary transfer boundaries (0, 8MB, 8MB+1)",
  {
    skip:
      process.platform === "win32"
        ? "POSIX /bin/sh and double-quote filenames require POSIX filesystem"
        : false,
  },
  () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "rf-sh-test-"));
  try {
    const weirdFile = path.join(tmpDir, `a 'quote' "dbl" file.bin`);
    const payload = Buffer.from("hello world\n");
    const expectedSha = crypto.createHash("sha256").update(payload).digest("hex");
    fs.writeFileSync(weirdFile, payload);

    const statOut = execFileSync("sh", ["-c", transferMod.REMOTE_STAT_SH, "rf-stat", weirdFile, "1"], {
      encoding: "utf8",
    });
    const parsedStat = transferMod.parseNullRecords(statOut);
    assert.equal(parsedStat.fields.STATUS, "file");
    assert.equal(parsedStat.fields.SIZE, String(payload.length));
    assert.equal(parsedStat.fields.SHA256, expectedSha);

    const lsOut = execFileSync("sh", ["-c", transferMod.REMOTE_LIST_DIR_SH, "rf-ls", tmpDir], {
      encoding: "utf8",
    });
    const parsedLs = transferMod.parseNullRecords(lsOut);
    assert.equal(parsedLs.entries.length, 1);
    assert.equal(parsedLs.entries[0].name, `a 'quote' "dbl" file.bin`);

    // Fake hc shim on PATH that supports `hc exec --on <m> -- <argv...>` and `hc exec -i --on <m> -- <argv...>`
    // plus an optional TRUNCATE_AT env var to simulate hc's 8 MB stdout cut!
    const binDir = path.join(tmpDir, "bin");
    fs.mkdirSync(binDir);
    const hcShim = path.join(binDir, "hc");
    fs.writeFileSync(
      hcShim,
      [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        'sub="${1:-}"; shift || true',
        '[ "$sub" = "exec" ] || { echo "unsupported" >&2; exit 2; }',
        "while [ $# -gt 0 ]; do",
        '  case "$1" in',
        "    -i) shift ;;",
        "    --on) shift 2 ;;",
        "    --) shift; break ;;",
        "    *) shift ;;",
        "  esac",
        "done",
        'if [ -n "${RF_TRUNCATE_AT:-}" ]; then',
        '  "$@" | head -c "$RF_TRUNCATE_AT"',
        "  exit 0",
        "fi",
        'exec "$@"',
        "",
      ].join("\n"),
      { mode: 0o755 },
    );

    const testEnv = { ...process.env, PATH: `${binDir}:${process.env.PATH}` };
    const sizes = [0, 8 * 1024 * 1024, 8 * 1024 * 1024 + 1];

    for (const sz of sizes) {
      const srcFile = path.join(tmpDir, `src-${sz}.bin`);
      const remoteCopy = path.join(tmpDir, `remote-${sz}.bin`);
      const dlCopy = path.join(tmpDir, `dl-${sz}.bin`);
      const buf = sz === 0 ? Buffer.alloc(0) : crypto.randomBytes(sz);
      const sha = crypto.createHash("sha256").update(buf).digest("hex");
      fs.writeFileSync(srcFile, buf);

      // Chunked upload using real LOCAL_UL_CHUNK_SH
      const totalChunks = sz === 0 ? 0 : Math.ceil(sz / transferMod.CHUNK_SIZE);
      const remoteTmp = execFileSync(
        "sh",
        ["-c", 'mktemp -- "${1}.part.XXXXXX"', "mk", remoteCopy],
        { encoding: "utf8" },
      ).trim();
      for (let i = 0; i < totalChunks; i += 1) {
        const off1 = i * transferMod.CHUNK_SIZE + 1;
        const len = Math.min(transferMod.CHUNK_SIZE, sz - i * transferMod.CHUNK_SIZE);
        execFileSync(
          "sh",
          ["-c", transferMod.LOCAL_UL_CHUNK_SH, "ul", srcFile, String(off1), String(len), "m1", remoteTmp],
          { env: testEnv },
        );
      }
      execFileSync("sh", ["-c", transferMod.LOCAL_FINALIZE_SH, "mv", remoteTmp, remoteCopy]);
      assert.equal(crypto.createHash("sha256").update(fs.readFileSync(remoteCopy)).digest("hex"), sha);

      // Chunked download using real LOCAL_DL_INIT_SH + LOCAL_DL_CHUNK_SH + LOCAL_FINALIZE_SH
      const dlTmp = execFileSync("sh", ["-c", transferMod.LOCAL_DL_INIT_SH, "dl-init", dlCopy], {
        encoding: "utf8",
      }).trim();
      for (let i = 0; i < totalChunks; i += 1) {
        const off1 = i * transferMod.CHUNK_SIZE + 1;
        const len = Math.min(transferMod.CHUNK_SIZE, sz - i * transferMod.CHUNK_SIZE);
        execFileSync(
          "sh",
          ["-c", transferMod.LOCAL_DL_CHUNK_SH, "dl", "m1", remoteCopy, String(off1), String(len), dlTmp],
          { env: testEnv },
        );
      }
      execFileSync("sh", ["-c", transferMod.LOCAL_FINALIZE_SH, "mv", dlTmp, dlCopy]);
      assert.equal(crypto.createHash("sha256").update(fs.readFileSync(dlCopy)).digest("hex"), sha);
    }

    // Simulated truncation fails cleanly without leaving a partial file at dlBad
    const badSrc = path.join(tmpDir, "src-8388609.bin");
    const dlBad = path.join(tmpDir, "dl-truncated.bin");
    const badTmp = execFileSync("sh", ["-c", transferMod.LOCAL_DL_INIT_SH, "dl-init", dlBad], {
      encoding: "utf8",
    }).trim();
    assert.throws(() => {
      execFileSync(
        "sh",
        ["-c", transferMod.LOCAL_DL_CHUNK_SH, "dl", "m1", badSrc, "1", String(transferMod.CHUNK_SIZE), badTmp],
        { env: { ...testEnv, RF_TRUNCATE_AT: "100" }, stdio: "pipe" },
      );
    });
    fs.rmSync(badTmp, { force: true });
    assert.equal(fs.existsSync(dlBad), false);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("3. transfer.js checks conflicts, chunk boundaries, non-POSIX errors, and cleans temp files on failure", async () => {
  const env = resetHerdrTestEnv({
    hcImpl: async (args) => {
      if (args[0] === "file" && args[1] === "edit") {
        return { code: 1, stdout: "", stderr: JSON.stringify({ error: { kind: "edit_failed", message: "old mismatch" } }) };
      }
      if (args[0] === "exec" && args.includes("rm")) {
        return { code: 0, stdout: "", stderr: "" };
      }
      if (args[0] === "exec" && args.includes("rf-stat")) {
        const p = args[args.length - 2];
        if (p.includes("win-box")) {
          return { code: 1, stdout: "", stderr: "cannot start sh: program not found" };
        }
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t10\0SHA256\t${"a".repeat(64)}\0`, stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  // Save conflict via hc file edit
  const conflict = await transferMod.saveRemoteTextFile("dev-box-01", "/srv/a.txt", "new", {
    expectedText: "old",
    expectedSha256: "a".repeat(64),
  });
  assert.equal(conflict.ok, false);
  assert.equal(conflict.conflict, true);

  // Non-POSIX machine gives clear error on statRemoteFile
  const nonPosix = await transferMod.statRemoteFile("win-box", "/srv/win-box.bin");
  assert.equal(nonPosix.ok, false);
  assert.equal(nonPosix.posixShell, false);
  assert.match(nonPosix.error, /POSIX shell/i);

  // Download refuses to overwrite existing local file unless overwrite: true
  env.execImpl = async (cmd, args) => {
    if (cmd === "sh" && args.includes("rf-lstat")) {
      return { code: 0, stdout: `PATH\t/Users/test/Downloads/a.bin\0STATUS\tfile\0SIZE\t5\0`, stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  const dlExists = await transferMod.downloadRemoteFile("dev-box-01", "/srv/a.bin", "/Users/test/Downloads/a.bin");
  assert.equal(dlExists.ok, false);
  assert.equal(dlExists.exists, true);

  // Download size/sha mismatch removes temp file and never calls mv
  const rmCalls = [];
  const mvCalls = [];
  const chunkArgs = [];
  env.hcImpl = async (args) => {
    if (args[0] === "exec" && args.includes("rf-stat")) {
      return { code: 0, stdout: `PATH\t/srv/big.bin\0STATUS\tfile\0SIZE\t8388609\0SHA256\t${"b".repeat(64)}\0`, stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  env.execImpl = async (cmd, args) => {
    if (cmd === "rm") {
      rmCalls.push(args);
      return { code: 0, stdout: "", stderr: "" };
    }
    if (cmd === "sh" && args.includes("rf-lstat")) {
      const p = args[args.indexOf("rf-lstat") + 1];
      if (p.includes(".part.")) {
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t8388608\0SHA256\t${"c".repeat(64)}\0`, stderr: "" };
      }
      return { code: 0, stdout: `PATH\t${p}\0STATUS\tmissing\0`, stderr: "" };
    }
    if (cmd === "sh" && args.includes("rf-dl-init")) {
      return { code: 0, stdout: "/Users/test/Downloads/big.bin.part.XYZ\n", stderr: "" };
    }
    if (cmd === "sh" && args.includes("rf-dl-chunk")) {
      chunkArgs.push(args);
      return { code: 0, stdout: "", stderr: "" };
    }
    if (cmd === "sh" && args.includes("rf-dl-mv")) {
      mvCalls.push(args);
      return { code: 0, stdout: "", stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  const dlBad = await transferMod.downloadRemoteFile("dev-box-01", "/srv/big.bin", "/Users/test/Downloads/big.bin");
  assert.equal(dlBad.ok, false);
  assert.match(dlBad.error, /verification failed/i);
  assert.equal(chunkArgs.length, 3); // 4MB + 4MB + 1B for 8MB+1
  assert.equal(mvCalls.length, 0);
  assert.equal(rmCalls.length, 1);
  assert.ok(rmCalls[0].includes("/Users/test/Downloads/big.bin.part.XYZ"));
});

test("4. RemoteFilesView honors checking(), zero render set_value(), markdown/source editing, save conflict, and tooltips", async () => {
  // checking() mode skips all hc/exec/writeTextFile side effects
  const checkEnv = resetHerdrTestEnv({
    checking: true,
    props: { machine: "dev-box-01", path: "/srv/README.md", overlay: "ov-1" },
    machines: [{ name: "dev-box-01", layout: "ready" }],
  });
  const checkView = new RemoteFilesView();
  checkView.init(checkEnv.props, checkEnv.createCx());
  renderWithGuard(checkEnv, () => checkView.render(checkEnv.createCx()));
  assert.equal(checkEnv.hcCalls.length, 0);
  assert.equal(checkEnv.execCalls.length, 0);
  assert.equal(checkEnv.writeTextFileCalls.length, 0);
  await checkView.close();

  // Live view: loads markdown, renders TextView.markdown, toggles Source, edits, hits conflict, force overwrites
  let remoteBody = "# Hello\n\nWorld";
  const remoteSha = "d".repeat(64);
  let editAttempt = 0;
  const env = resetHerdrTestEnv({
    props: { machine: "dev-box-01", path: "~/README.md", overlay: "ov-2", line: 3, column: 2 },
    machines: [
      { name: null, layout: "ready" },
      { name: "dev-box-01", layout: "ready" },
      { name: "dev-box-02", layout: "unavailable" },
    ],
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        return {
          code: 0,
          stdout: `PATH\t/home/u/README.md\0STATUS\tfile\0SIZE\t${remoteBody.length}\0SHA256\t${remoteSha}\0`,
          stderr: "",
        };
      }
      if (args[0] === "file" && args[1] === "read") {
        return { code: 0, stdout: JSON.stringify({ first: 1, last: 3, lines: 3, text: remoteBody }), stderr: "" };
      }
      if (args[0] === "file" && args[1] === "edit") {
        editAttempt += 1;
        return { code: 1, stdout: "", stderr: JSON.stringify({ error: { kind: "edit_failed", message: "changed" } }) };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "sh" && args.includes("rf-write")) {
        return { code: 0, stdout: JSON.stringify({ bytes: 20, path: "/home/u/README.md" }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new RemoteFilesView();
  view.init(env.props, env.createCx());
  await env.flushSpawns();

  let tree = renderWithGuard(env, () => view.render(env.createCx()));
  assert.equal(view.path, "/home/u/README.md");
  assert.equal(view.viewMode, "rendered");
  const mdEl = findById(tree, "rf-markdown-view");
  assert.ok(mdEl, "Expected rendered TextView.markdown");
  assert.equal(mdEl._props.text, remoteBody);
  assert.deepEqual(view.editorState.selected_range(), { start: 10, end: 10 });

  // Open machine Popup and check explicit scroll height > 0
  findById(tree, "rf-machine-trigger")._handlers.click(null, env.createCx());
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  const scrollH = findPopupScrollHeight(tree, "rf-machine-scroll");
  assert.ok(typeof scrollH === "number" && scrollH > 0, `Expected positive popup scroll height, got ${scrollH}`);

  // Switch to Edit Source and edit text
  findById(tree, "rf-mode-source")._handlers.click(null, env.createCx());
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  assert.ok(findById(tree, "rf-body-editor"));
  view.editorState.set_value("# Updated");
  view.editorState._emit("change", {}, env.createCx());
  assert.equal(view.dirty, true);
  tree = renderWithGuard(env, () => view.render(env.createCx()));

  // Save hits conflict -> opens confirm banner without writing
  findById(tree, "rf-save")._handlers.click(null, env.createCx());
  await env.flushSpawns();
  assert.equal(editAttempt, 1);
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  assert.ok(findById(tree, "rf-confirm-banner"));
  assert.ok(findById(tree, "rf-confirm-overwrite"));

  // Confirm overwrite -> writes via staging file and clears dirty
  findById(tree, "rf-confirm-overwrite")._handlers.click(null, env.createCx());
  await env.flushSpawns();
  assert.equal(view.dirty, false);
  assert.equal(env.writeTextFileCalls.length, 1);
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  assert.match(collectText(tree).join(" "), /Saved to dev-box-01:\/home\/u\/README\.md/);

  // Verify every clickable control has string id and non-empty tooltip
  const clickables = collectAllClickables(tree);
  assert.ok(clickables.length >= 6);
  for (const node of clickables) {
    assert.equal(typeof node._id, "string", `Expected string id on clickable ${node.tag}`);
    assert.ok(String(getTooltip(node)).trim().length > 0, `Missing tooltip on ${node._id}`);
  }

  // Pick upload file and verify upload bar
  env.pickFilesResult = ["/Users/test/local.bin"];
  findById(tree, "rf-upload")._handlers.click(null, env.createCx());
  await env.flushSpawns();
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  assert.ok(findById(tree, "rf-upload-bar"));
  assert.equal(view.uploadDestInput.value(), "/home/u/local.bin");

  // Transfer progress strip renders while transfer is active
  view.transfer = {
    phase: "download",
    name: "big.bin",
    bytesDone: 4 * 1024 * 1024,
    totalBytes: 20 * 1024 * 1024,
    chunk: 1,
    totalChunks: 5,
    cancelled: false,
  };
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  assert.ok(findById(tree, "rf-transfer-strip"));
  assert.ok(findById(tree, "rf-transfer-cancel"));
  findById(tree, "rf-transfer-cancel")._handlers.click(null, env.createCx());
  assert.equal(view.transfer.cancelled, true);

  await view.close();
});

test("5. RemoteFilesView opens non-markdown as source, navigates dirs, and confirms download overwrites", async () => {
  const env = resetHerdrTestEnv({
    props: { machine: "dev-box-01", path: "/srv/app/src/app.py", overlay: "ov-3" },
    machines: [{ name: "dev-box-01", layout: "ready" }],
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        const p = args[args.length - 2];
        if (p === "/srv/app/src") {
          return { code: 0, stdout: `PATH\t/srv/app/src\0STATUS\tdir\0`, stderr: "" };
        }
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t14\0SHA256\t${"e".repeat(64)}\0`, stderr: "" };
      }
      if (args[0] === "exec" && args.includes("rf-ls")) {
        return { code: 0, stdout: "CWD\t/srv/app/src\0F\tapp.py\0D\tsub\0", stderr: "" };
      }
      if (args[0] === "file" && args[1] === "read") {
        return { code: 0, stdout: JSON.stringify({ first: 1, last: 1, lines: 1, text: "print('hello')\n" }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "sh" && args.includes("rf-lstat")) {
        const p = args[args.indexOf("rf-lstat") + 1];
        if (p === "/Users/test/Downloads/app.py") {
          return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t10\0`, stderr: "" };
        }
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tmissing\0`, stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new RemoteFilesView();
  view.init(env.props, env.createCx());
  await env.flushSpawns();

  let tree = renderWithGuard(env, () => view.render(env.createCx()));
  assert.equal(view.fileKind, "text");
  assert.equal(view.viewMode, "source");
  assert.ok(findById(tree, "rf-body-editor"));

  // Download hits existing file -> prompts confirm with Save as copy / Overwrite / Choose folder
  findById(tree, "rf-download")._handlers.click(null, env.createCx());
  await env.flushSpawns();
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  assert.ok(findById(tree, "rf-confirm-dl-copy"));
  assert.ok(findById(tree, "rf-confirm-dl-overwrite"));
  assert.ok(findById(tree, "rf-confirm-dl-folder"));

  // Navigate to parent folder and see directory listing
  findById(tree, "rf-up")._handlers.click(null, env.createCx());
  await env.flushSpawns();
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  assert.equal(view.fileKind, "dir");
  assert.ok(findById(tree, "rf-body-dir"));
  assert.ok(findById(tree, "rf-dir-entry-0"));

  await view.close();
});

test("6. team.json layout registers both port-forward and remote-files link_handlers in order", () => {
  const layout = JSON.parse(fs.readFileSync(path.join(process.cwd(), "herdr", "layouts", "team.json"), "utf8"));
  assert.ok(Array.isArray(layout.link_handlers));
  const pfIdx = layout.link_handlers.indexOf("port-forward");
  const rfIdx = layout.link_handlers.indexOf("remote-files");
  assert.ok(pfIdx >= 0, "team.json link_handlers must include port-forward");
  assert.ok(rfIdx > pfIdx, "team.json link_handlers must list remote-files after port-forward");

  const rfMod = JSON.parse(fs.readFileSync(path.join(process.cwd(), "herdr", "mods", "remote-files", "mod.json"), "utf8"));
  assert.equal(rfMod.place, "none");
  assert.ok(Array.isArray(rfMod.link_handlers) && rfMod.link_handlers.some((r) => r.kind === "file"));
});

test("7. remote-files runHc and transfer operations time out cleanly via sleep when hc hangs", async () => {
  const env = resetHerdrTestEnv({
    hcImpl: () => new Promise(() => {}),
  });
  let sleepCalls = 0;
  const sleep = () => {
    sleepCalls += 1;
    return Promise.resolve();
  };

  await assert.rejects(
    () => transferMod.runHc(["exec", "--on", "dev-box-01", "--", "true"], { timeoutMs: 25, sleep }),
    /timed out after 25ms/,
  );
  assert.equal(sleepCalls, 1);

  const statRes = await transferMod.statRemoteFile("dev-box-01", "/srv/app/a.txt", { timeoutMs: 25, sleep });
  assert.equal(statRes.ok, false);
  assert.match(statRes.error, /timed out after 25ms/);

  const viewRes = await transferMod.readRemoteFileForView("dev-box-01", "/srv/app/a.txt", { timeoutMs: 25, sleep });
  assert.equal(viewRes.ok, false);
  assert.match(viewRes.error, /timed out after 25ms/);

  // RemoteFilesView.loadRemote forwards asyncCx.sleep and surfaces timeout error without leaving loading stuck
  const viewEnv = resetHerdrTestEnv({
    hcImpl: () => new Promise(() => {}),
    props: { machine: "dev-box-01", path: "/srv/app/a.txt" },
  });
  const view = new RemoteFilesView();
  const initCx = viewEnv.createCx();
  viewEnv.checking = true;
  view.init(viewEnv.props, initCx);
  viewEnv.checking = false;

  const spawnCx = viewEnv.createCx();
  const origSpawn = spawnCx.spawn;
  let viewSleeps = 0;
  spawnCx.spawn = (fn) =>
    origSpawn((asyncCx) => {
      asyncCx.sleep = () => {
        viewSleeps += 1;
        return Promise.resolve();
      };
      return fn(asyncCx);
    });
  view.loadRemote(spawnCx, { pathOverride: "/srv/app/a.txt" });
  await viewEnv.flushSpawns();
  assert.ok(viewSleeps >= 1);
  assert.equal(view.loading, false);
  assert.equal(view.fileKind, "error");
  assert.match(view.errorMsg, /timed out/);
  await view.close();
});

test("8. RemoteFilesView defaults to focused remote terminal cwd on palette open and accepts path arguments", async () => {
  // 8a. Palette mod.open (no props.path, no props.machine) defaults to focused remote terminal machine + cwd
  const readPaths = [];
  const env = resetHerdrTestEnv({
    props: { overlay: "ov-palette" },
    machines: [
      { name: "dev-box-01", layout: "ready" },
      { name: "dev-box-02", layout: "ready" },
    ],
    spaces: [{ id: "sp1", active: true, machine: "dev-box-01", folder: "/srv/other" }],
    terminals: [{ address: "dev-box-02/t9", cwd: "/tmp/rf-demo", state: "live" }],
    focused: { terminal: "dev-box-02/t9", cwd: "/tmp/rf-demo" },
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        const p = args[args.length - 2];
        readPaths.push({ on: args[args.indexOf("--on") + 1], path: p });
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tdir\0`, stderr: "" };
      }
      if (args[0] === "exec" && args.includes("rf-ls")) {
        return { code: 0, stdout: "CWD\t/tmp/rf-demo\0F\tREADME-remote.md\0", stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const paletteView = new RemoteFilesView();
  paletteView.init(env.props, env.createCx());
  await env.flushSpawns();
  assert.equal(paletteView.machine, "dev-box-02");
  assert.equal(paletteView.path, "/tmp/rf-demo");
  assert.equal(paletteView.pathInput.value(), "/tmp/rf-demo");
  assert.equal(paletteView.pathInput.is_focused(), true);
  assert.deepEqual(readPaths, [{ on: "dev-box-02", path: "/tmp/rf-demo" }]);
  assert.equal(paletteView.fileKind, "dir");
  await paletteView.close();

  // 8b. Accepts relative path argument via _props resolved against focused terminal cwd + :line:col
  const relEnv = resetHerdrTestEnv({
    props: { overlay: "ov-arg" },
    machines: [{ name: "dev-box-02", layout: "ready" }],
    focused: { terminal: "dev-box-02/t9", cwd: "/tmp/rf-demo" },
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        const p = args[args.length - 2];
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t5\0SHA256\t${"a".repeat(64)}\0`, stderr: "" };
      }
      if (args[0] === "file" && args[1] === "read") {
        return { code: 0, stdout: JSON.stringify({ first: 1, last: 2, lines: 2, text: "a\nbc\n" }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const relView = new RemoteFilesView();
  relView.init({ path: "README-remote.md:2:2" }, relEnv.createCx());
  await relEnv.flushSpawns();
  assert.equal(relView.machine, "dev-box-02");
  assert.equal(relView.path, "/tmp/rf-demo/README-remote.md");
  assert.equal(relView.initialLine, 2);
  assert.equal(relView.initialColumn, 2);
  await relView.close();

  // 8c. Focused local terminal cwd does NOT leak onto a remote machine
  const localEnv = resetHerdrTestEnv({
    props: { overlay: "ov-local" },
    machines: [{ name: "dev-box-01", layout: "ready" }],
    spaces: [{ id: "sp-local", active: true, machine: null, folder: "/Users/test/work" }],
    focused: { terminal: "t1", cwd: "/Users/test/work" },
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        return { code: 0, stdout: `PATH\t/home/user\0STATUS\tdir\0`, stderr: "" };
      }
      if (args[0] === "exec" && args.includes("rf-ls")) {
        return { code: 0, stdout: "CWD\t/home/user\0", stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const localView = new RemoteFilesView();
  localView.init(localEnv.props, localEnv.createCx());
  await localEnv.flushSpawns();
  assert.equal(localView.machine, "dev-box-01");
  assert.equal(localView.pathInput.value(), "/home/user");
  await localView.close();
});

test("9. C-144: staged saveRemoteTextFile fails closed on stat failure or missing verified SHA-256", async () => {
  const largeText = "x".repeat(transferMod.INLINE_EDIT_CHAR_LIMIT + 100);
  const largeNext = "y".repeat(transferMod.INLINE_EDIT_CHAR_LIMIT + 100);
  const writeCalls = [];

  // (a) statRemoteFile fails (!st.ok)
  const env = resetHerdrTestEnv({
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        return { code: 1, stdout: "", stderr: "network unreachable" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "sh" && args.includes("rf-write")) writeCalls.push(args);
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const statFail = await transferMod.saveRemoteTextFile("dev-box-01", "/srv/big.txt", largeNext, {
    expectedText: largeText,
    expectedSha256: "a".repeat(64),
    stagePath: "/tmp/rf-stage-test-1",
  });
  assert.equal(statFail.ok, false);
  assert.match(statFail.error, /network unreachable/);
  assert.equal(env.writeTextFileCalls.length, 0);
  assert.equal(writeCalls.length, 0);

  // (b) existing file lacks expectedSha256 baseline even when expectedText is non-null
  env.hcImpl = async (args) => {
    if (args[0] === "exec" && args.includes("rf-stat")) {
      return {
        code: 0,
        stdout: `PATH\t/srv/big.txt\0STATUS\tfile\0SIZE\t${largeText.length}\0`,
        stderr: "",
      };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  const noBaseline = await transferMod.saveRemoteTextFile("dev-box-01", "/srv/big.txt", largeNext, {
    expectedText: largeText,
    expectedSha256: "",
    stagePath: "/tmp/rf-stage-test-2",
  });
  assert.equal(noBaseline.ok, false);
  assert.equal(noBaseline.conflict, true);
  assert.equal(env.writeTextFileCalls.length, 0);
  assert.equal(writeCalls.length, 0);

  // (c) expectedSha256 is set but remote stat returns empty SHA256
  env.hcImpl = async (args) => {
    if (args[0] === "exec" && args.includes("rf-stat")) {
      return {
        code: 0,
        stdout: `PATH\t/srv/big.txt\0STATUS\tfile\0SIZE\t${largeText.length}\0SHA256\t\0`,
        stderr: "",
      };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  const emptyRemoteHash = await transferMod.saveRemoteTextFile("dev-box-01", "/srv/big.txt", largeNext, {
    expectedText: largeText,
    expectedSha256: "a".repeat(64),
    stagePath: "/tmp/rf-stage-test-3",
  });
  assert.equal(emptyRemoteHash.ok, false);
  assert.equal(emptyRemoteHash.conflict, true);
  assert.equal(env.writeTextFileCalls.length, 0);
  assert.equal(writeCalls.length, 0);
});

test("10. C-145: cancelling host switch with unsaved edits keeps view.machine on original host", async () => {
  const editTargets = [];
  let resolveBoxB = null;
  const env = resetHerdrTestEnv({
    props: { machine: "box-a", path: "/srv/doc.txt", overlay: "ov-c145" },
    machines: [
      { name: "box-a", layout: "ready" },
      { name: "box-b", layout: "ready" },
    ],
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        const on = args[args.indexOf("--on") + 1];
        const p = args[args.length - 2];
        if (on === "box-b" && resolveBoxB) {
          await resolveBoxB.promise;
        }
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t2\0SHA256\t${"a".repeat(64)}\0`, stderr: "" };
      }
      if (args[0] === "file" && args[1] === "read") {
        const on = args[args.indexOf("--on") + 1];
        return { code: 0, stdout: JSON.stringify({ first: 1, last: 1, lines: 1, text: on === "box-b" ? "B1" : "A1" }), stderr: "" };
      }
      if (args[0] === "file" && args[1] === "edit") {
        editTargets.push(args[args.indexOf("--on") + 1]);
        return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new RemoteFilesView();
  view.init(env.props, env.createCx());
  await env.flushSpawns();
  assert.equal(view.machine, "box-a");

  // Edit file so view is dirty
  view.editorState.set_value("A2");
  view.editorState._emit("change", {}, env.createCx());
  assert.equal(view.dirty, true);

  // Open machine popup and pick box-b -> prompts discard without mutating view.machine
  let tree = renderWithGuard(env, () => view.render(env.createCx()));
  findById(tree, "rf-machine-trigger")._handlers.click(null, env.createCx());
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  findById(tree, "rf-machine-item-1")._handlers.click(null, env.createCx());
  assert.equal(view.machine, "box-a");
  assert.equal(view.pendingConfirm?.kind, "discard-edits");
  assert.equal(view.pendingConfirm?.nextMachine, "box-b");

  // Cancel -> Save targets box-a (never box-b)
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  findById(tree, "rf-confirm-cancel")._handlers.click(null, env.createCx());
  assert.equal(view.machine, "box-a");
  assert.equal(view.pendingConfirm, null);

  tree = renderWithGuard(env, () => view.render(env.createCx()));
  findById(tree, "rf-save")._handlers.click(null, env.createCx());
  await env.flushSpawns();
  assert.deepEqual(editTargets, ["box-a"]);
  assert.equal(view.dirty, false);

  // Edit again, pick box-b, confirm discard -> machine stays box-a until box-b load completes
  view.editorState.set_value("A3");
  view.editorState._emit("change", {}, env.createCx());
  let releaseBoxB;
  resolveBoxB = { promise: new Promise((r) => { releaseBoxB = r; }) };

  tree = renderWithGuard(env, () => view.render(env.createCx()));
  findById(tree, "rf-machine-trigger")._handlers.click(null, env.createCx());
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  findById(tree, "rf-machine-item-1")._handlers.click(null, env.createCx());
  tree = renderWithGuard(env, () => view.render(env.createCx()));
  findById(tree, "rf-confirm-discard")._handlers.click(null, env.createCx());
  assert.equal(view.loading, true);
  assert.equal(view.machine, "box-a");
  assert.equal(view.pendingLoad?.machine, "box-b");

  releaseBoxB();
  await env.flushSpawns();
  assert.equal(view.loading, false);
  assert.equal(view.machine, "box-b");
  assert.equal(view.loadedText, "B1");
  await view.close();
});

test("11. C-146: save completion recomputes dirty against live editor buffer and guards same document", async () => {
  let editDeferred = null;
  let editStarted = null;
  const shaV1 = "1".repeat(64);
  const shaV2 = "2".repeat(64);
  let statCount = 0;
  const env = resetHerdrTestEnv({
    props: { machine: "box-a", path: "/srv/note.txt", overlay: "ov-c146" },
    machines: [{ name: "box-a", layout: "ready" }],
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        statCount += 1;
        const p = args[args.length - 2];
        const sha = statCount >= 3 ? shaV2 : shaV1;
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t2\0SHA256\t${sha}\0`, stderr: "" };
      }
      if (args[0] === "file" && args[1] === "read") {
        return { code: 0, stdout: JSON.stringify({ first: 1, last: 1, lines: 1, text: "v0" }), stderr: "" };
      }
      if (args[0] === "file" && args[1] === "edit") {
        editStarted?.();
        await editDeferred.promise;
        return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new RemoteFilesView();
  view.init(env.props, env.createCx());
  await env.flushSpawns();

  // Edit to v1 and start saving
  let releaseEdit;
  let markEditStarted;
  editDeferred = { promise: new Promise((r) => { releaseEdit = r; }) };
  const editReady = new Promise((r) => { markEditStarted = r; });
  editStarted = markEditStarted;
  view.editorState.set_value("v1");
  view.editorState._emit("change", {}, env.createCx());
  view.saveFile(env.createCx());
  assert.equal(view.saving, true);
  await editReady;

  // User edits buffer to v2 while save of v1 is still in flight
  view.editorState.set_value("v2");
  view.editorState._emit("change", {}, env.createCx());
  assert.equal(view.dirty, true);

  // Resolve save of v1 -> loadedText is v1, dirty MUST stay true because buffer is v2
  releaseEdit();
  await env.flushSpawns();
  assert.equal(view.saving, false);
  assert.equal(view.loadedText, "v1");
  assert.equal(view.sha256, shaV2);
  assert.equal(view.editorState.value(), "v2");
  assert.equal(view.dirty, true);

  // If document reloads mid-save, stale save completion must not overwrite new doc metadata
  let releaseEdit2;
  editDeferred = { promise: new Promise((r) => { releaseEdit2 = r; }) };
  const editReady2 = new Promise((r) => { markEditStarted = r; });
  editStarted = markEditStarted;
  const origHc = env.hcImpl;
  env.hcImpl = async (args) => {
    if (args[0] === "file" && args[1] === "read") {
      return { code: 0, stdout: JSON.stringify({ first: 1, last: 1, lines: 1, text: "reloaded" }), stderr: "" };
    }
    return origHc(args);
  };
  view.saveFile(env.createCx());
  await editReady2;
  view.loadRemote(env.createCx(), { pathOverride: "/srv/note.txt", force: true });
  await Promise.resolve();
  await Promise.resolve();
  releaseEdit2();
  await env.flushSpawns();
  assert.equal(view.loadedText, "reloaded");
  assert.equal(view.dirty, false);
  await view.close();
});

test("12. C-147: loadRemote keeps committed path/machine until load completes and blocks saveFile while loading", async () => {
  let releaseSecondRead = null;
  let editCalls = 0;
  let readErr = false;
  const env = resetHerdrTestEnv({
    props: { machine: "box-a", path: "/srv/a.txt", overlay: "ov-c147" },
    machines: [
      { name: "box-a", layout: "ready" },
      { name: "box-b", layout: "ready" },
    ],
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        const p = args[args.length - 2];
        if (p === "/srv/b.txt" && releaseSecondRead) {
          await releaseSecondRead.promise;
        }
        if (p === "/srv/b.txt" && readErr) {
          return { code: 1, stdout: "", stderr: "permission denied" };
        }
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t6\0SHA256\t${"f".repeat(64)}\0`, stderr: "" };
      }
      if (args[0] === "file" && args[1] === "read") {
        const p = args[args.length - 1];
        return { code: 0, stdout: JSON.stringify({ first: 1, last: 1, lines: 1, text: p === "/srv/b.txt" ? "file-B" : "file-A" }), stderr: "" };
      }
      if (args[0] === "file" && args[1] === "edit") {
        editCalls += 1;
        return { code: 0, stdout: JSON.stringify({ ok: true }), stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const view = new RemoteFilesView();
  view.init(env.props, env.createCx());
  await env.flushSpawns();
  assert.equal(view.path, "/srv/a.txt");
  view.editorState.set_value("edited-A");
  view.editorState._emit("change", {}, env.createCx());

  // Start forced load to /srv/b.txt (pending)
  let finishB;
  releaseSecondRead = { promise: new Promise((r) => { finishB = r; }) };
  readErr = true;
  view.loadRemote(env.createCx(), { machineOverride: "box-b", pathOverride: "/srv/b.txt", force: true });
  assert.equal(view.loading, true);
  assert.equal(view.machine, "box-a");
  assert.equal(view.path, "/srv/a.txt");
  assert.deepEqual(view.pendingLoad, { machine: "box-b", path: "/srv/b.txt" });

  // Loading body displays pending target; direct saveFile AND Cmd+S are blocked
  const loadingTree = renderWithGuard(env, () => view.render(env.createCx()));
  assert.match(collectText(loadingTree).join(" "), /Loading \/srv\/b\.txt from box-b/);
  view.saveFile(env.createCx());
  view.saveFile(env.createCx(), { forceOverwrite: true });
  const root = findById(loadingTree, "remote-files-root");
  root._handlers.key_down({ key: "s", modifiers: { control: true } }, env.createCx());
  assert.equal(view.saving, false);
  assert.equal(editCalls, 0);

  // Error commits target so Retry targets box-b:/srv/b.txt and clears old buffer metadata
  finishB();
  await env.flushSpawns();
  assert.equal(editCalls, 0);
  assert.equal(view.loading, false);
  assert.equal(view.fileKind, "error");
  assert.equal(view.machine, "box-b");
  assert.equal(view.path, "/srv/b.txt");
  assert.equal(view.loadedText, null);
  assert.equal(view.sha256, "");
  assert.equal(view.dirty, false);
  assert.match(view.errorMsg, /permission denied/);
  await view.close();
});

test(
  "13. C-148: atomic no-clobber finalize refuses to overwrite concurrently created files",
  { skip: process.platform === "win32" ? "POSIX ln no-clobber requires POSIX filesystem" : false },
  async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "rf-noclobber-"));
    try {
      // (a) Real POSIX /bin/sh LOCAL_FINALIZE_SH tests
      const tmp1 = path.join(tmpDir, "a.tmp");
      const dest1 = path.join(tmpDir, "a.txt");
      fs.writeFileSync(tmp1, "new-content");
      fs.writeFileSync(dest1, "existing-content");
      let caught = null;
      try {
        execFileSync("sh", ["-c", transferMod.LOCAL_FINALIZE_SH, "rf-mv", tmp1, dest1, "0"], {
          encoding: "utf8",
          stdio: "pipe",
        });
      } catch (e) {
        caught = e;
      }
      assert.ok(caught, "Expected non-zero exit when destination already exists");
      assert.equal(caught.status, 17);
      assert.match(String(caught.stderr), /RF_EXISTS/);
      assert.equal(fs.readFileSync(dest1, "utf8"), "existing-content");
      assert.equal(fs.existsSync(tmp1), true);

      // Dangling symlink also fails closed without clobbering
      const tmpSym = path.join(tmpDir, "s.tmp");
      const destSym = path.join(tmpDir, "dangling");
      fs.writeFileSync(tmpSym, "payload");
      fs.symlinkSync("/nonexistent-target-rf", destSym);
      let symErr = null;
      try {
        execFileSync("sh", ["-c", transferMod.LOCAL_FINALIZE_SH, "rf-mv", tmpSym, destSym, "0"], {
          encoding: "utf8",
          stdio: "pipe",
        });
      } catch (e) {
        symErr = e;
      }
      assert.ok(symErr);
      assert.equal(symErr.status, 17);
      assert.equal(fs.readlinkSync(destSym), "/nonexistent-target-rf");

      // overwrite="1" replaces atomically
      execFileSync("sh", ["-c", transferMod.LOCAL_FINALIZE_SH, "rf-mv", tmp1, dest1, "1"]);
      assert.equal(fs.readFileSync(dest1, "utf8"), "new-content");
      assert.equal(fs.existsSync(tmp1), false);

      // Missing dest with overwrite="0" publishes and removes temp link
      const tmpNew = path.join(tmpDir, "n.tmp");
      const destNew = path.join(tmpDir, "n.txt");
      fs.writeFileSync(tmpNew, "fresh");
      execFileSync("sh", ["-c", transferMod.LOCAL_FINALIZE_SH, "rf-mv", tmpNew, destNew, "0"]);
      assert.equal(fs.readFileSync(destNew, "utf8"), "fresh");
      assert.equal(fs.existsSync(tmpNew), false);

      // (b) downloadRemoteFile and uploadLocalFile pass "0" and map exit 17 to { ok: false, exists: true }
      const sha = "a".repeat(64);
      const dlRm = [];
      const ulRm = [];
      let dlOverwriteArg = null;
      let ulOverwriteArg = null;
      const env = resetHerdrTestEnv({
        hcImpl: async (args) => {
          if (args[0] === "exec" && args.includes("rf-stat")) {
            const p = args[args.length - 2];
            if (p.includes(".part.")) {
              return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t5\0SHA256\t${sha}\0`, stderr: "" };
            }
            if (p === "/srv/ul-dest.bin") {
              return { code: 0, stdout: `PATH\t${p}\0STATUS\tmissing\0`, stderr: "" };
            }
            return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t5\0SHA256\t${sha}\0`, stderr: "" };
          }
          if (args[0] === "exec" && args.includes("rf-ul-init")) {
            return { code: 0, stdout: "/srv/ul-dest.bin.part.XYZ\n", stderr: "" };
          }
          if (args[0] === "exec" && args.includes("rf-ul-mv")) {
            ulOverwriteArg = args[args.length - 1];
            return { code: 17, stdout: "", stderr: "RF_EXISTS: destination already exists\n" };
          }
          if (args[0] === "exec" && args.includes("rm")) {
            ulRm.push(args);
            return { code: 0, stdout: "", stderr: "" };
          }
          return { code: 0, stdout: "", stderr: "" };
        },
        execImpl: async (cmd, args) => {
          if (cmd === "sh" && args.includes("rf-lstat")) {
            const p = args[args.indexOf("rf-lstat") + 1];
            if (p.includes(".part.") || p === "/tmp/local-src.bin") {
              return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t5\0SHA256\t${sha}\0`, stderr: "" };
            }
            return { code: 0, stdout: `PATH\t${p}\0STATUS\tmissing\0`, stderr: "" };
          }
          if (cmd === "sh" && args.includes("rf-dl-init")) {
            return { code: 0, stdout: "/tmp/dl-dest.bin.part.XYZ\n", stderr: "" };
          }
          if (cmd === "sh" && args.includes("rf-dl-mv")) {
            dlOverwriteArg = args[args.length - 1];
            return { code: 17, stdout: "", stderr: "RF_EXISTS: destination already exists\n" };
          }
          if (cmd === "rm") {
            dlRm.push(args);
            return { code: 0, stdout: "", stderr: "" };
          }
          return { code: 0, stdout: "", stderr: "" };
        },
      });

      const dlRes = await transferMod.downloadRemoteFile("box-a", "/srv/src.bin", "/tmp/dl-dest.bin", {
        overwrite: false,
      });
      assert.equal(dlRes.ok, false);
      assert.equal(dlRes.exists, true);
      assert.equal(dlOverwriteArg, "0");
      assert.equal(dlRm.length, 1);

      const ulRes = await transferMod.uploadLocalFile("box-a", "/tmp/local-src.bin", "/srv/ul-dest.bin", {
        overwrite: false,
      });
      assert.equal(ulRes.ok, false);
      assert.equal(ulRes.exists, true);
      assert.equal(ulOverwriteArg, "0");
      assert.equal(ulRm.length, 1);
      assert.ok(env.hcCalls.every((c) => !(c[0] === "exec" && c.includes("mv"))));
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  },
);

test("14. C-149: cancellation during final SHA-256 verification prevents finalize and cleans temp file", async () => {
  const sha = "b".repeat(64);

  // Download cancelled during statLocalFile verification
  let dlCancelled = false;
  let dlMvCalls = 0;
  const dlRmCalls = [];
  const env = resetHerdrTestEnv({
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        return { code: 0, stdout: `PATH\t/srv/a.bin\0STATUS\tfile\0SIZE\t5\0SHA256\t${sha}\0`, stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "sh" && args.includes("rf-lstat")) {
        const p = args[args.indexOf("rf-lstat") + 1];
        if (p.includes(".part.")) {
          dlCancelled = true;
          return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t5\0SHA256\t${sha}\0`, stderr: "" };
        }
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tmissing\0`, stderr: "" };
      }
      if (cmd === "sh" && args.includes("rf-dl-init")) {
        return { code: 0, stdout: "/tmp/a.bin.part.CAN\n", stderr: "" };
      }
      if (cmd === "sh" && args.includes("rf-dl-mv")) {
        dlMvCalls += 1;
        return { code: 0, stdout: "", stderr: "" };
      }
      if (cmd === "rm") {
        dlRmCalls.push(args);
        return { code: 0, stdout: "", stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });
  const dlRes = await transferMod.downloadRemoteFile("box-a", "/srv/a.bin", "/tmp/a.bin", {
    isCancelled: () => dlCancelled,
  });
  assert.equal(dlRes.ok, false);
  assert.equal(dlRes.cancelled, true);
  assert.equal(dlMvCalls, 0);
  assert.equal(dlRmCalls.length, 1);

  // Upload cancelled during statRemoteFile verification
  let ulCancelled = false;
  let ulMvCalls = 0;
  const ulRmCalls = [];
  env.hcImpl = async (args) => {
    if (args[0] === "exec" && args.includes("rf-stat")) {
      const p = args[args.length - 2];
      if (p.includes(".part.")) {
        ulCancelled = true;
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t5\0SHA256\t${sha}\0`, stderr: "" };
      }
      return { code: 0, stdout: `PATH\t${p}\0STATUS\tmissing\0`, stderr: "" };
    }
    if (args[0] === "exec" && args.includes("rf-ul-init")) {
      return { code: 0, stdout: "/srv/b.bin.part.CAN\n", stderr: "" };
    }
    if (args[0] === "exec" && args.includes("rf-ul-mv")) {
      ulMvCalls += 1;
      return { code: 0, stdout: "", stderr: "" };
    }
    if (args[0] === "exec" && args.includes("rm")) {
      ulRmCalls.push(args);
      return { code: 0, stdout: "", stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  env.execImpl = async (cmd, args) => {
    if (cmd === "sh" && args.includes("rf-lstat")) {
      const p = args[args.indexOf("rf-lstat") + 1];
      return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t5\0SHA256\t${sha}\0`, stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  const ulRes = await transferMod.uploadLocalFile("box-a", "/tmp/b.bin", "/srv/b.bin", {
    isCancelled: () => ulCancelled,
  });
  assert.equal(ulRes.ok, false);
  assert.equal(ulRes.cancelled, true);
  assert.equal(ulMvCalls, 0);
  assert.equal(ulRmCalls.length, 1);
});

test(
  "15. F-073: uploadLocalFile and downloadRemoteFile orchestrate exact chunks at 0, CHUNK_SIZE, and CHUNK_SIZE+1",
  { skip: process.platform === "win32" ? "POSIX /bin/sh required" : false },
  async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "rf-boundary-orch-"));
    try {
      const binDir = path.join(tmpDir, "bin");
      fs.mkdirSync(binDir);
      const hcShim = path.join(binDir, "hc");
      fs.writeFileSync(
        hcShim,
        [
          "#!/usr/bin/env bash",
          "set -euo pipefail",
          'sub="${1:-}"; shift || true',
          '[ "$sub" = "exec" ] || { echo "unsupported" >&2; exit 2; }',
          "while [ $# -gt 0 ]; do",
          '  case "$1" in',
          "    -i) shift ;;",
          "    --on) shift 2 ;;",
          "    --) shift; break ;;",
          "    *) shift ;;",
          "  esac",
          "done",
          'exec "$@"',
          "",
        ].join("\n"),
        { mode: 0o755 },
      );
      const testEnv = { ...process.env, PATH: `${binDir}:${process.env.PATH}` };
      const runShell = (cmd, args) => {
        try {
          const out = execFileSync(cmd, args, { env: testEnv, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
          return { code: 0, stdout: out, stderr: "" };
        } catch (err) {
          return {
            code: typeof err.status === "number" ? err.status : 1,
            stdout: String(err.stdout || ""),
            stderr: String(err.stderr || err.message || ""),
          };
        }
      };

      const chunkSize = transferMod.CHUNK_SIZE;
      const cases = [
        { sz: 0, ranges: [] },
        { sz: chunkSize, ranges: [[1, chunkSize]] },
        { sz: chunkSize + 1, ranges: [[1, chunkSize], [chunkSize + 1, 1]] },
      ];

      for (const { sz, ranges } of cases) {
        const srcFile = path.join(tmpDir, `src-${sz}.bin`);
        const remoteCopy = path.join(tmpDir, `remote-${sz}.bin`);
        const dlCopy = path.join(tmpDir, `dl-${sz}.bin`);
        const buf = sz === 0 ? Buffer.alloc(0) : crypto.randomBytes(sz);
        const sha = crypto.createHash("sha256").update(buf).digest("hex");
        fs.writeFileSync(srcFile, buf);

        const ulChunkRanges = [];
        const dlChunkRanges = [];
        const ulProgress = [];
        const dlProgress = [];

        resetHerdrTestEnv({
          hcImpl: async (args) => runShell(hcShim, args),
          execImpl: async (cmd, args) => {
            if (cmd === "sh" && args.includes("rf-ul-chunk")) {
              const idx = args.indexOf("rf-ul-chunk");
              ulChunkRanges.push([Number(args[idx + 2]), Number(args[idx + 3])]);
            }
            if (cmd === "sh" && args.includes("rf-dl-chunk")) {
              const idx = args.indexOf("rf-dl-chunk");
              dlChunkRanges.push([Number(args[idx + 3]), Number(args[idx + 4])]);
            }
            return runShell(cmd, args);
          },
        });

        const ulRes = await transferMod.uploadLocalFile("dev-box-01", srcFile, remoteCopy, {
          onProgress: (ev) => ulProgress.push(ev),
        });
        assert.equal(ulRes.ok, true, `upload failed for size=${sz}: ${ulRes.error}`);
        assert.equal(ulRes.size, sz);
        assert.equal(ulRes.sha256, sha);
        assert.deepEqual(ulChunkRanges, ranges);
        assert.equal(ulProgress.at(-1).bytesDone, sz);
        assert.equal(ulProgress.at(-1).totalChunks, ranges.length);
        assert.equal(crypto.createHash("sha256").update(fs.readFileSync(remoteCopy)).digest("hex"), sha);

        const dlRes = await transferMod.downloadRemoteFile("dev-box-01", remoteCopy, dlCopy, {
          onProgress: (ev) => dlProgress.push(ev),
        });
        assert.equal(dlRes.ok, true, `download failed for size=${sz}: ${dlRes.error}`);
        assert.equal(dlRes.size, sz);
        assert.equal(dlRes.sha256, sha);
        assert.deepEqual(dlChunkRanges, ranges);
        assert.equal(dlProgress.at(-1).bytesDone, sz);
        assert.equal(dlProgress.at(-1).totalChunks, ranges.length);
        assert.equal(crypto.createHash("sha256").update(fs.readFileSync(dlCopy)).digest("hex"), sha);
      }
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  },
);

test("16. F-074: equal-length SHA-256 mismatch fails verification, removes temp file, and never finalizes", async () => {
  const size = 8388609;
  const expectedSha = "a".repeat(64);
  const corruptSha = "b".repeat(64);

  // Download: same size (8388609), different SHA-256
  const dlRmCalls = [];
  const dlMvCalls = [];
  const env = resetHerdrTestEnv({
    hcImpl: async (args) => {
      if (args[0] === "exec" && args.includes("rf-stat")) {
        return { code: 0, stdout: `PATH\t/srv/same-len.bin\0STATUS\tfile\0SIZE\t${size}\0SHA256\t${expectedSha}\0`, stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
    execImpl: async (cmd, args) => {
      if (cmd === "sh" && args.includes("rf-lstat")) {
        const p = args[args.indexOf("rf-lstat") + 1];
        if (p.includes(".part.")) {
          return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t${size}\0SHA256\t${corruptSha}\0`, stderr: "" };
        }
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tmissing\0`, stderr: "" };
      }
      if (cmd === "sh" && args.includes("rf-dl-init")) {
        return { code: 0, stdout: "/Users/test/Downloads/same-len.bin.part.SHA\n", stderr: "" };
      }
      if (cmd === "sh" && args.includes("rf-dl-chunk")) {
        return { code: 0, stdout: "", stderr: "" };
      }
      if (cmd === "sh" && args.includes("rf-dl-mv")) {
        dlMvCalls.push(args);
        return { code: 0, stdout: "", stderr: "" };
      }
      if (cmd === "rm") {
        dlRmCalls.push(args);
        return { code: 0, stdout: "", stderr: "" };
      }
      return { code: 0, stdout: "", stderr: "" };
    },
  });

  const dlRes = await transferMod.downloadRemoteFile("dev-box-01", "/srv/same-len.bin", "/Users/test/Downloads/same-len.bin");
  assert.equal(dlRes.ok, false);
  assert.match(dlRes.error, /verification failed/i);
  assert.match(dlRes.error, new RegExp(`expected size=${size} sha=${expectedSha.slice(0, 12)}, got size=${size} sha=${corruptSha.slice(0, 12)}`));
  assert.equal(dlMvCalls.length, 0);
  assert.equal(dlRmCalls.length, 1);
  assert.ok(dlRmCalls[0].includes("/Users/test/Downloads/same-len.bin.part.SHA"));

  // Upload: same size (8388609), different SHA-256
  const ulRmCalls = [];
  const ulMvCalls = [];
  env.hcImpl = async (args) => {
    if (args[0] === "exec" && args.includes("rf-stat")) {
      const p = args[args.length - 2];
      if (p.includes(".part.")) {
        return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t${size}\0SHA256\t${corruptSha}\0`, stderr: "" };
      }
      return { code: 0, stdout: `PATH\t${p}\0STATUS\tmissing\0`, stderr: "" };
    }
    if (args[0] === "exec" && args.includes("rf-ul-init")) {
      return { code: 0, stdout: "/srv/same-len.bin.part.SHA\n", stderr: "" };
    }
    if (args[0] === "exec" && args.includes("rf-ul-mv")) {
      ulMvCalls.push(args);
      return { code: 0, stdout: "", stderr: "" };
    }
    if (args[0] === "exec" && args.includes("rm")) {
      ulRmCalls.push(args);
      return { code: 0, stdout: "", stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  env.execImpl = async (cmd, args) => {
    if (cmd === "sh" && args.includes("rf-lstat")) {
      const p = args[args.indexOf("rf-lstat") + 1];
      return { code: 0, stdout: `PATH\t${p}\0STATUS\tfile\0SIZE\t${size}\0SHA256\t${expectedSha}\0`, stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  const ulRes = await transferMod.uploadLocalFile("dev-box-01", "/tmp/same-len.bin", "/srv/same-len.bin");
  assert.equal(ulRes.ok, false);
  assert.match(ulRes.error, /verification failed/i);
  assert.match(ulRes.error, new RegExp(`expected size=${size} sha=${expectedSha.slice(0, 12)}, got size=${size} sha=${corruptSha.slice(0, 12)}`));
  assert.equal(ulMvCalls.length, 0);
  assert.equal(ulRmCalls.length, 1);
  assert.ok(ulRmCalls[0].includes("/srv/same-len.bin.part.SHA"));
});
