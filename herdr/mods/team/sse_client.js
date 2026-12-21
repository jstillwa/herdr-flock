// Streaming HTTP/1.1 Server-Sent Events (SSE) client over Herdr's `net` socket module.

import { checking } from "herdr";
import { connect as netConnect } from "net";
import { parseJsonSafe, withTimeout } from "./client_transport.js";
import { isTimeoutErrorMessage, recordDiagEvent } from "./diag_log.js";

export function parseHttpUrl(rawUrl) {
  const raw = String(rawUrl || "").trim();
  const match = raw.match(/^(https?):\/\/(\[[^\]]+\]|[^/:?#]+)(?::(\d+))?([^#]*)$/i);
  if (!match) return null;
  const scheme = match[1].toLowerCase();
  if (scheme !== "http") return null;
  const rawHost = match[2];
  const host = rawHost.startsWith("[") && rawHost.endsWith("]") ? rawHost.slice(1, -1) : rawHost;
  const port = match[3] ? Number(match[3]) : 80;
  if (!host || !Number.isInteger(port) || port <= 0 || port > 65535) return null;
  const hostHeader = match[3] ? `${rawHost}:${port}` : rawHost;
  const path = match[4] && match[4].startsWith("/") ? match[4] : `/${match[4] || ""}`;
  return { host, port, hostHeader, path };
}

export function decodeUtf8Bytes(bytes) {
  if (!bytes || bytes.length === 0) return "";
  let out = "";
  let i = 0;
  while (i < bytes.length) {
    const b0 = bytes[i];
    if (b0 < 0x80) {
      out += String.fromCharCode(b0);
      i += 1;
    } else if ((b0 & 0xe0) === 0xc0 && i + 1 < bytes.length) {
      const cp = ((b0 & 0x1f) << 6) | (bytes[i + 1] & 0x3f);
      out += String.fromCharCode(cp);
      i += 2;
    } else if ((b0 & 0xf0) === 0xe0 && i + 2 < bytes.length) {
      const cp = ((b0 & 0x0f) << 12) | ((bytes[i + 1] & 0x3f) << 6) | (bytes[i + 2] & 0x3f);
      out += String.fromCharCode(cp);
      i += 3;
    } else if ((b0 & 0xf8) === 0xf0 && i + 3 < bytes.length) {
      const cp =
        ((b0 & 0x07) << 18) |
        ((bytes[i + 1] & 0x3f) << 12) |
        ((bytes[i + 2] & 0x3f) << 6) |
        (bytes[i + 3] & 0x3f);
      const u = cp - 0x10000;
      out += String.fromCharCode(0xd800 + (u >> 10), 0xdc00 + (u & 0x3ff));
      i += 4;
    } else {
      out += "\uFFFD";
      i += 1;
    }
  }
  return out;
}

function concatBytes(a, b) {
  if (!a || a.length === 0) return b;
  if (!b || b.length === 0) return a;
  const out = new Uint8Array(a.length + b.length);
  out.set(a, 0);
  out.set(b, a.length);
  return out;
}

function findHeaderBoundary(buf) {
  for (let i = 0; i <= buf.length - 2; i += 1) {
    if (
      i <= buf.length - 4 &&
      buf[i] === 13 &&
      buf[i + 1] === 10 &&
      buf[i + 2] === 13 &&
      buf[i + 3] === 10
    ) {
      return { index: i, sepLen: 4 };
    }
    if (buf[i] === 10 && buf[i + 1] === 10) {
      return { index: i, sepLen: 2 };
    }
  }
  return null;
}

function findLineEnd(buf, start = 0) {
  for (let i = start; i < buf.length; i += 1) {
    if (buf[i] === 10) {
      const hasCr = i > start && buf[i - 1] === 13;
      return { lineEnd: hasCr ? i - 1 : i, nextOffset: i + 1 };
    }
  }
  return null;
}

export class ChunkedStreamDecoder {
  constructor() {
    this.buf = new Uint8Array(0);
    this.done = false;
  }

  push(chunk) {
    if (this.done) return "";
    this.buf = concatBytes(this.buf, chunk);
    let out = "";
    while (!this.done) {
      const line = findLineEnd(this.buf, 0);
      if (!line) break;
      const sizeText = decodeUtf8Bytes(this.buf.subarray(0, line.lineEnd)).split(";", 1)[0].trim();
      const size = Number.parseInt(sizeText, 16);
      if (!Number.isFinite(size) || size < 0) {
        throw new Error(`Invalid HTTP chunk size: ${sizeText}`);
      }
      if (size === 0) {
        this.done = true;
        this.buf = new Uint8Array(0);
        break;
      }
      const bodyStart = line.nextOffset;
      const bodyEnd = bodyStart + size;
      let afterLen = 0;
      if (this.buf.length >= bodyEnd + 2 && this.buf[bodyEnd] === 13 && this.buf[bodyEnd + 1] === 10) {
        afterLen = 2;
      } else if (this.buf.length >= bodyEnd + 1 && this.buf[bodyEnd] === 10) {
        afterLen = 1;
      } else if (this.buf.length < bodyEnd + 2) {
        break;
      } else {
        throw new Error("Malformed HTTP chunk terminator");
      }
      out += decodeUtf8Bytes(this.buf.subarray(bodyStart, bodyEnd));
      this.buf = this.buf.subarray(bodyEnd + afterLen);
    }
    return out;
  }
}

export function consumeSseBuffer(textBuf, onEvent) {
  const parts = String(textBuf || "").split(/\r?\n\r?\n/);
  const rest = parts.pop() ?? "";
  for (const rawFrame of parts) {
    if (!rawFrame) continue;
    const dataLines = [];
    for (const rawLine of rawFrame.split(/\r?\n/)) {
      if (!rawLine || rawLine.startsWith(":")) continue;
      if (rawLine.startsWith("data:")) {
        const val = rawLine.slice(5);
        dataLines.push(val.startsWith(" ") ? val.slice(1) : val);
      }
    }
    if (dataLines.length === 0) continue;
    const payload = parseJsonSafe(dataLines.join("\n"));
    if (payload && typeof payload === "object" && payload.revision != null) {
      const rev = Number(payload.revision);
      if (Number.isFinite(rev)) onEvent(rev, payload);
    }
  }
  return rest;
}

function logSseFailure(url, err, startedAt, timeoutMs, level, fallbackErr) {
  const errMsg = String(err?.message || err || fallbackErr);
  const isTimeout = isTimeoutErrorMessage(errMsg);
  recordDiagEvent({
    level,
    event: isTimeout ? "sse_timeout" : "sse_error",
    method: "GET",
    target: url,
    duration_ms: Date.now() - startedAt,
    timeout_ms: isTimeout ? timeoutMs : undefined,
    error: isTimeout ? "timeout" : fallbackErr,
    detail: errMsg,
  });
}

function classifySseHttpStatus(url, status, startedAt) {
  if (status >= 200 && status < 300) return null;
  const reason = status === 404 ? "not_found" : (status === 401 || status === 403 ? "unauthorized" : "http_error");
  recordDiagEvent({
    level: status === 404 ? "warn" : "error",
    event: "sse_http_error",
    method: "GET",
    target: url,
    status,
    duration_ms: Date.now() - startedAt,
    error: reason === "http_error" ? `http_${status}` : reason,
  });
  return { reason, status };
}

export async function subscribeRevisionEvents({
  url,
  token = "",
  lastRevision = null,
  sleep = null,
  connectTimeoutMs = 10000,
  readTimeoutMs = 60000,
  onOpen = null,
  onRevision = null,
  signal = null,
  connectFn = null,
} = {}) {
  if (checking()) return { reason: "checking" };
  if (signal?.aborted) return { reason: "aborted" };

  const parsed = parseHttpUrl(url);
  if (!parsed) return { reason: "unsupported" };

  const startedAt = Date.now();
  const dial = typeof connectFn === "function" ? connectFn : netConnect;
  let socket;
  let dialAbandoned = false;
  let socketClosed = false;
  const closeOnce = (s) => {
    if (!s || socketClosed) return;
    socketClosed = true;
    try {
      s.close?.();
    } catch {
      // ignore close failures
    }
  };
  const dialPromise = Promise.resolve().then(() => dial(parsed.host, parsed.port));
  dialPromise.then(
    (lateSock) => {
      if (dialAbandoned || signal?.aborted) {
        closeOnce(lateSock);
      }
    },
    () => {},
  );
  try {
    socket = await withTimeout(dialPromise, connectTimeoutMs, `sse connect ${url}`, sleep);
  } catch (err) {
    dialAbandoned = true;
    logSseFailure(url, err, startedAt, connectTimeoutMs, "error", "sse_connect_error");
    throw err;
  }

  if (signal) {
    signal.closeSocket = () => {
      closeOnce(socket);
    };
  }

  try {
    if (signal?.aborted) return { reason: "aborted" };

    const reqLines = [
      `GET ${parsed.path} HTTP/1.1`,
      `Host: ${parsed.hostHeader}`,
      "Accept: text/event-stream",
      "Cache-Control: no-cache",
      "Connection: keep-alive",
    ];
    if (token) reqLines.push(`Authorization: Bearer ${token}`);
    if (lastRevision !== null && lastRevision !== undefined && Number.isFinite(Number(lastRevision))) {
      reqLines.push(`Last-Event-ID: ${Number(lastRevision)}`);
    }
    await withTimeout(socket.write(`${reqLines.join("\r\n")}\r\n\r\n`), connectTimeoutMs, `sse request ${url}`, sleep);

    let rawBytes = new Uint8Array(0);
    let headerInfo = null;
    while (!headerInfo) {
      if (signal?.aborted) return { reason: "aborted" };
      const chunk = await withTimeout(socket.read(8192), connectTimeoutMs, `sse headers ${url}`, sleep);
      if (chunk === null) return { reason: "eof" };
      rawBytes = concatBytes(rawBytes, chunk);
      headerInfo = findHeaderBoundary(rawBytes);
      if (!headerInfo && rawBytes.length > 32768) {
        throw new Error("SSE response headers exceeded 32 KiB");
      }
    }

    const headerText = decodeUtf8Bytes(rawBytes.subarray(0, headerInfo.index));
    const headerLines = headerText.split(/\r?\n/);
    const statusMatch = (headerLines[0] || "").match(/^HTTP\/\d+\.\d+\s+(\d{3})/i);
    const status = statusMatch ? Number(statusMatch[1]) : 0;
    const statusErr = classifySseHttpStatus(url, status, startedAt);
    if (statusErr) return statusErr;

    let isChunked = false;
    for (let i = 1; i < headerLines.length; i += 1) {
      const idx = headerLines[i].indexOf(":");
      if (idx <= 0) continue;
      const name = headerLines[i].slice(0, idx).trim().toLowerCase();
      const value = headerLines[i].slice(idx + 1).trim().toLowerCase();
      if (name === "transfer-encoding" && value.includes("chunked")) isChunked = true;
    }

    if (typeof onOpen === "function") onOpen();

    const chunkDecoder = isChunked ? new ChunkedStreamDecoder() : null;
    let sseText = "";
    const pushBodyBytes = (bytes) => {
      if (!bytes || bytes.length === 0) return;
      const decoded = chunkDecoder ? chunkDecoder.push(bytes) : decodeUtf8Bytes(bytes);
      if (!decoded) return;
      sseText = consumeSseBuffer(sseText + decoded, (rev, payload) => {
        if (typeof onRevision === "function") onRevision(rev, payload);
      });
    };

    const remainder = rawBytes.subarray(headerInfo.index + headerInfo.sepLen);
    if (remainder.length > 0) pushBodyBytes(remainder);

    while (!signal?.aborted && !(chunkDecoder && chunkDecoder.done)) {
      const chunk = await withTimeout(socket.read(8192), readTimeoutMs, `sse read ${url}`, sleep);
      if (chunk === null) return { reason: "eof" };
      pushBodyBytes(chunk);
    }

    return { reason: signal?.aborted ? "aborted" : "eof" };
  } catch (err) {
    if (!signal?.aborted) {
      const tMs = String(err?.message || "").includes("sse read") ? readTimeoutMs : connectTimeoutMs;
      logSseFailure(url, err, startedAt, tMs, "warn", "sse_stream_error");
    }
    throw err;
  } finally {
    if (signal) signal.closeSocket = null;
    closeOnce(socket);
  }
}
