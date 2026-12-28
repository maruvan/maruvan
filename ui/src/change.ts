// What the user changed in the form of a project and did not save yet: the path of a field and
// its new value. The file may change meanwhile; what the user did not touch follows it.
export type Json = Record<string, unknown>;
/** By path, such as "limits/max_bytes"; null takes the field out of the file. */
export type Edits = Record<string, unknown>;

const same = (one: unknown, other: unknown) =>
  JSON.stringify(one ?? null) === JSON.stringify(other ?? null);

function saved(file: Json, path: string): unknown {
  let value: unknown = file;
  for (const name of path.split("/")) value = (value as Json | null | undefined)?.[name];
  return value;
}

/** What a field shows. */
export function valueAt(file: Json, edits: Edits, path: string): unknown {
  return path in edits ? (edits[path] ?? undefined) : saved(file, path);
}

/** The edits with one more. A field that is again as the file has it is not one of them. */
export function withEdit(file: Json, edits: Edits, path: string, value: unknown): Edits {
  const { [path]: _, ...others } = edits;
  return same(saved(file, path), value) ? others : { ...others, [path]: value ?? null };
}

/** A section that a component changes as a whole, such as the options of the strategy. */
export function sectionAt(file: Json, edits: Edits, path: string): Json {
  const section = { ...(saved(file, path) as Json | undefined) };
  for (const [name, value] of Object.entries(edits)) {
    if (!name.startsWith(`${path}/`)) continue;
    const key = name.slice(path.length + 1);
    if (value === null) delete section[key];
    else section[key] = value;
  }
  return section;
}

export function withSection(file: Json, edits: Edits, path: string, section: Json): Edits {
  const names = new Set([...Object.keys(sectionAt(file, edits, path)), ...Object.keys(section)]);
  let result = edits;
  for (const name of names) result = withEdit(file, result, `${path}/${name}`, section[name]);
  return result;
}

/** The edits that the file does not have yet, as the server takes them (RFC 7396). */
export function patchOf(file: Json, edits: Edits): Json {
  const patch: Json = {};
  for (const [path, value] of Object.entries(edits)) {
    if (same(saved(file, path), value)) continue;
    const names = path.split("/");
    const last = names.pop() as string;
    let place = patch;
    for (const name of names) {
      place[name] ??= {};
      place = place[name] as Json;
    }
    place[last] = value;
  }
  return patch;
}
