// Terminal control sequences are formatting, not log content.
// eslint-disable-next-line no-control-regex -- the escape and bell bytes delimit ANSI commands
const ANSI_RE = /\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[=>]/g;
export function stripAnsi(s: string): string {
  return s.replace(ANSI_RE, "");
}
