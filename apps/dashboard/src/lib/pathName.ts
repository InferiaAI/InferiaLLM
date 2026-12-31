// Match the gateway's create rules. The router decodes escaped slashes before
// matching a path, and browsers normalize dot segments before sending a URL.
export function validPathName(value: string) {
  const name = value.trim();
  return !!name && !/^\.+$/.test(name) && !/[/\\\p{Cc}]/u.test(name);
}

export const pathNameHelp = "Enter a name without slashes or control characters. A name cannot consist only of dots.";

export function encodePathName(name: string) {
  if (!validPathName(name)) throw new Error(pathNameHelp);
  // Preserve the original spelling of stored names, including any spaces.
  return encodeURIComponent(name);
}
