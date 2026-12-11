import { GRAPHITE_THEME, renderNodeToHtml, wrapDesktopShell } from "../renderer.mjs";
import { sanitizeTree } from "../sanitize.mjs";
import { createView, setupEnv } from "./env.mjs";
import { renderRoomStage } from "./room.mjs";

export function buildShot6LoadTeam() {
  const env = setupEnv({ viewId: "room", drawerTab: "bead" });
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));
  const stageHtml = renderRoomStage({ env, state, drawerTab: "bead" });

  const ovProps = {
    overlay: "ov-load-team",
    overlayKind: "load-team",
    teamSlug: "acme-core",
    machine: "dev-box-01",
    repo: "/home/dev/work/acme-api",
  };
  const { view: ovView } = createView(env, "overlay", ovProps, state);
  ovView.overlayState.team = "acme-core";
  ovView.overlayState.lastTeamSlug = "acme-core";
  ovView.overlayState.teamMode = "team";
  ovView.overlayState.teamTitle = "Acme Core";
  ovView.overlayState.teamTitleDirty = true;
  ovView.overlayState.teamTitleInput.set_value("Acme Core");
  ovView.overlayState.project = "acme-api";
  ovView.overlayState.projectDirty = true;
  ovView.overlayState.projectInput.set_value("acme-api");
  ovView.overlayState.machine = "dev-box-01";
  ovView.overlayState.repo = "/home/dev/work/acme-api";
  ovView.overlayState.repoDirty = true;
  ovView.overlayState.repoInput.set_value("/home/dev/work/acme-api");
  ovView.overlayState.bypassPermissions = true;

  const prevProps = env.props;
  env.props = ovProps;
  const ovTree = sanitizeTree(ovView.render(cx), { highlightMachine: "dev-box-01" });
  env.props = prevProps;

  const t = GRAPHITE_THEME;
  const overlayHtml = `
    <div style="position:absolute;inset:0;background:rgba(8,9,11,0.68);display:flex;align-items:center;justify-content:center;z-index:50;">
      <div style="width:660px;height:872px;border-radius:12px;border:1px solid ${t.border};box-shadow:0 24px 64px rgba(0,0,0,0.72);overflow:hidden;">
        ${renderNodeToHtml(ovTree)}
      </div>
    </div>
  `;

  return wrapDesktopShell({ sidebarHtml: renderNodeToHtml(sbTree), stageHtml, overlayHtml });
}

export function buildShot8CreateTemp() {
  const env = setupEnv({ viewId: "room", drawerTab: "bead" });
  const cx = env.createCx();
  const { view: sbView, state } = createView(env, "sidebar");
  const sbTree = sanitizeTree(sbView.render(cx));
  const stageHtml = renderRoomStage({ env, state, drawerTab: "bead" });

  const ovProps = {
    overlay: "ov-create-temp",
    overlayKind: "create-temp",
    leadTarget: {
      address: "dev-box-01/lead-01",
      displayName: "Floor Lead",
      agentSlug: "orchestrator",
      project: "acme-api",
      machine: "dev-box-01",
      repo: "/home/dev/work/acme-api",
    },
    machine: "dev-box-01",
    repo: "/home/dev/work/acme-api",
    project: "acme-api",
    leadAddr: "dev-box-01/lead-01",
    parentAddr: "dev-box-01/lead-01",
  };
  const prevProps = env.props;
  env.props = ovProps;
  const { view: ovView } = createView(env, "overlay", ovProps, state);
  ovView.overlayState.machine = "dev-box-01";
  ovView.overlayState.machineDirty = true;
  ovView.overlayState.repo = "/home/dev/work/acme-api";
  ovView.overlayState.repoDirty = true;
  ovView.overlayState.repoInput.set_value("/home/dev/work/acme-api");
  ovView.overlayState.noWorktree = false;
  ovView.overlayState.bead = "acme-102";
  ovView.overlayState.beadPickerOpen = false;
  ovView.overlayState.task = "Write pytest coverage for SQLITE_BUSY retry backoff";
  ovView.overlayState.taskInput.set_value(ovView.overlayState.task);

  const ed = ovView.overlayState.agentEd;
  ed.mode = "form";
  ed.slugVal = "temp-sqlite-qa";
  ed.displayNameVal = "SQLite QA Temp";
  ed.harness = "claude";
  ed.modelVal = "sonnet";
  ed.roleVal = "QA Specialist";
  ed.thinking = "high";
  ed.keepWorktree = "on_dirty";
  ed.maxHopsVal = "20";
  ed.bypassPermissions = false;
  ed.groups = { read: true, edit: true, command: true, mcp: false };
  ed.editRegexVal = "^tests/.*\\.py$";
  ed.editDescVal = "Test files only";
  ed.descriptionVal = "Focused ephemeral QA worker for SQLite retry tests.";
  ed.slugInput.set_value(ed.slugVal);
  ed.displayNameInput.set_value(ed.displayNameVal);
  ed.modelInput.set_value(ed.modelVal);
  ed.roleInput.set_value(ed.roleVal);
  ed.maxHopsInput.set_value(ed.maxHopsVal);
  ed.editRegexInput.set_value(ed.editRegexVal);
  ed.editDescInput.set_value(ed.editDescVal);
  ed.descriptionInput.set_value(ed.descriptionVal);

  const ovTree = sanitizeTree(ovView.render(cx), { highlightMachine: "dev-box-01" });
  env.props = prevProps;

  const t = GRAPHITE_THEME;
  const overlayHtml = `
    <div style="position:absolute;inset:0;background:rgba(8,9,11,0.68);display:flex;align-items:center;justify-content:center;z-index:50;">
      <div style="width:680px;height:884px;border-radius:12px;border:1px solid ${t.border};box-shadow:0 24px 64px rgba(0,0,0,0.72);overflow:hidden;">
        ${renderNodeToHtml(ovTree)}
      </div>
    </div>
  `;

  return wrapDesktopShell({ sidebarHtml: renderNodeToHtml(sbTree), stageHtml, overlayHtml });
}
