// Native Node test events only: no XML, test stdout, diagnostics, or timing data.
const MAX_BYTES = 4 * 1024 * 1024;
const MAX_CASES = 10000;

function identity(data, parents) {
  if (!Number.isInteger(data.nesting)) throw new Error("Invalid native test nesting");
  if (data.nesting < 0 || data.nesting > 64) {
    throw new Error("Invalid native test nesting");
  }
  if (typeof data.name !== "string" || !data.name || Buffer.byteLength(data.name) > 16384) {
    throw new Error("Invalid native test name");
  }
  const path = parents.slice(0, data.nesting);
  if (path.length !== data.nesting || path.some((part) => typeof part !== "string")) {
    throw new Error("Incomplete native test ancestry");
  }
  return [...path, data.name];
}

function status(event) {
  if (event.data.skip !== undefined && event.data.skip !== false) return "skip";
  if (event.data.todo !== undefined && event.data.todo !== false) return "todo";
  if (["cancelledByParent", "testAborted"].includes(event.data.details?.error?.failureType)) return "cancel";
  return event.type === "test:pass" ? "pass" : "fail";
}

function kindOf(data, path, parents) {
  const kind = data.details?.type;
  if (kind === "suite") return kind;
  if (kind !== "test") throw new Error("Invalid native test kind");
  // A test with t.test() children is a container, not an additional leaf case.
  return parents.length > path.length ? "group" : "test";
}

export default async function* report(source) {
  const tests = [];
  const parents = [];
  let size = 128;
  for await (const event of source) {
    if (event.type === "test:start") {
      const path = identity(event.data, parents);
      parents.length = 0;
      parents.push(...path);
    }
    if (event.type !== "test:pass" && event.type !== "test:fail") continue;
    const path = identity(event.data, parents);
    const record = { name: event.data.name, path, kind: kindOf(event.data, path, parents), status: status(event) };
    size += Buffer.byteLength(JSON.stringify(record)) + 1;
    if (size > MAX_BYTES || tests.length >= MAX_CASES) throw new Error("Native report exceeds bounds");
    tests.push(record);
  }
  if (!tests.length) throw new Error("Native test report contains no results");
  yield JSON.stringify({ schema_version: 1, complete: true, tests });
}
