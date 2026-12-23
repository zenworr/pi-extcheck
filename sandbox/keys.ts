// Turns key names into what a terminal sends. Names are Pi's own, such as "ctrl+shift+x" or "pageUp".
const MODIFIERS = { shift: 1, alt: 2, ctrl: 4, super: 8 };
const LETTERS: Record<string, string> = { up: "A", down: "B", right: "C", left: "D", home: "H", end: "F", f1: "P", f2: "Q", f3: "R", f4: "S" };
const NUMBERS: Record<string, number> = { insert: 2, delete: 3, pageUp: 5, pageDown: 6, f5: 15, f6: 17, f7: 18, f8: 19, f9: 20, f10: 21, f11: 23, f12: 24 };
const CHARACTERS: Record<string, string> = { enter: "\r", escape: "\x1b", tab: "\t", backspace: "\x7f", space: " " };

/** A key name, or any other text as it is. */
export function encodeKey(key: string) {
  const [, prefix, name] = /^((?:(?:shift|alt|ctrl|super)\+)*)(.+)$/s.exec(key) ?? ["", "", key];
  const modifiers = prefix.split("+").filter(Boolean).reduce((sum, m) => sum | MODIFIERS[m as keyof typeof MODIFIERS], 0);
  if (LETTERS[name]) return modifiers ? `\x1b[1;${modifiers + 1}${LETTERS[name]}` : `\x1b${/^f/.test(name) ? "O" : "["}${LETTERS[name]}`;
  if (NUMBERS[name]) return `\x1b[${NUMBERS[name]}${modifiers ? `;${modifiers + 1}` : ""}~`;
  if (!modifiers) return CHARACTERS[name] ?? key;
  const character = CHARACTERS[name] ?? name;
  if ([...character].length !== 1) throw Error(`there is no key ${key}`);
  if (modifiers === MODIFIERS.ctrl && /[a-z]/.test(character)) return String.fromCharCode(character.charCodeAt(0) & 31);
  if (modifiers === MODIFIERS.alt && /[a-z]/.test(character)) return `\x1b${character}`;
  if (modifiers === MODIFIERS.shift && name === "tab") return "\x1b[Z";
  return `\x1b[${character.codePointAt(0)};${modifiers + 1}u`;
}
