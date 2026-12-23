import { randomUUID } from "node:crypto";
import { lstatSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";

// Store an imported image in the app profile. Never persist a renderer-supplied path.
function checkedImage(value: unknown) {
  if (value === "") return value;
  if (typeof value !== "string" || value.length > 5_593_000) throw new Error("image");
  const match = /^data:image\/(jpeg|png|webp);base64,/.exec(value);
  if (!match) throw new Error("image");
  const data = value.slice(match[0].length);
  const bytes = Buffer.from(data, "base64");
  if (bytes.length > 4 * 1024 * 1024 || bytes.toString("base64") !== data) throw new Error("size");
  const header = bytes.subarray(0, 12).toString("hex");
  if (
    match[1] === "jpeg"
      ? !header.startsWith("ffd8ff")
      : match[1] === "png"
        ? !header.startsWith("89504e470d0a1a0a")
        : !/^52494646[0-9a-f]{8}57454250$/.test(header)
  )
    throw new Error("format");
  return value;
}

export function skin(directory: string, value?: string) {
  const file = join(directory, "desktop-background.bin");
  if (value === undefined) {
    const info = lstatSync(file, { throwIfNoEntry: false });
    if (!info || info.nlink !== 1 || !info.isFile() || info.size > 5_593_000) return "";
    return checkedImage(readFileSync(file, "utf8"));
  }
  const next = checkedImage(value);
  const temp = file + "." + randomUUID();
  writeFileSync(temp, next, { flag: "wx", mode: 0o600, flush: true });
  renameSync(temp, file);
  return next;
}

// Only launch browser authorization pages. The desktop never reads a browser profile.
export function authorizationUrl(input: unknown) {
  if (typeof input !== "string" || input.length > 8192 || /[\s\\]/.test(input))
    throw new Error("authorization");
  const url = new URL(input);
  if (url.protocol !== "https:" || url.port || url.username || url.password || url.hash)
    throw new Error("authorization");
  const valid = {
    "chatgpt.com": /^\/settings\/usage$/,
    "github.com": /^\/login\/device\/?$/,
    "auth.openai.com": /^\/(?:api\/accounts\/authorize|oauth\/authorize|codex\/device|device|authorize)\/?$/,
    "mcp.notion.com": /^\/(?:oauth\/)?authorize\/?$/,
    "www.notion.so": /^\/(?:install-integration|oauth\/authorize|v1\/oauth\/authorize)\/?$/,
    "api.notion.com": /^\/v1\/oauth\/authorize\/?$/
  };
  const host = url.hostname as keyof typeof valid;
  if (host === "chatgpt.com" && url.search) throw new Error("usage");
  if (!Object.hasOwn(valid, host) || !valid[host].test(url.pathname)) throw new Error("authorization");
  return url.href;
}
