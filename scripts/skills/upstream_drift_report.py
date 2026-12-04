"""Pure validation, tree-change selection and bounded Cloudflare drift rendering."""
import hashlib
import html
import json
import re

UPSTREAM = "https://github.com/cloudflare/skills"
MARKER = "<!-- agent-platform:cloudflare-skill-drift:v1 -->"
SHA = re.compile(r"[0-9a-f]{40}\Z")
MAX_PATHS = 30


def commit(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError("Expected an immutable 40-character Git commit")
    return value


def validate_lock(lock):
    if lock.get("schema_version") != 1 or lock.get("repository") != UPSTREAM:
        raise ValueError("Unsupported upstream lock source/schema")
    base = commit(lock["commit"])
    groups = lock["skills"]
    if not groups or any(not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", group) for group in groups):
        raise ValueError("Invalid imported skill groups")
    return base


def validate_inventory(lock, inventory):
    # The retained local licenses/cloudflare-skills-LICENSE maps to root LICENSE.
    expected = set(lock["files"]) | set(lock["overlays"]) | {"LICENSE"}
    expected.update(f"skills/{group}/SKILL.md" for group in lock["skills"])
    if not expected.issubset(inventory):
        raise ValueError("Lock paths no longer map to the pinned upstream tree")


def diff_header(raw):
    header = raw.decode("ascii").split()
    if len(header) != 5 or not re.fullmatch(r":[0-7]{6}", header[0]):
        raise ValueError("Malformed Git diff header")
    old_mode, mode, old_blob, blob, status = header
    if not re.fullmatch(r"[0-7]{6}", mode) or not SHA.fullmatch(old_blob) or not SHA.fullmatch(blob):
        raise ValueError("Malformed Git diff objects")
    if not re.fullmatch(r"[AMDT]|[RC][0-9]{1,3}", status):
        raise ValueError("Unsupported Git diff status")
    return dict(status=status, old_blob=old_blob, blob=blob, old_mode=old_mode[1:], mode=mode)


def parse_diff(raw):
    """Parse complete NUL-delimited raw Git output, including both rename paths."""
    if not raw:
        return []
    fields = raw.split(b"\0")
    if fields.pop() != b"":
        raise ValueError("Truncated Git diff")
    changes = []
    index = 0
    while index < len(fields):
        change = diff_header(fields[index])
        index += 1
        count = 2 if change["status"][0] in "RC" else 1
        if index + count > len(fields) or any(not field for field in fields[index:index + count]):
            raise ValueError("Truncated Git diff paths")
        paths = [field.decode("utf-8", "surrogateescape") for field in fields[index:index + count]]
        index += count
        changes.append(dict(change, old_path=paths[0], path=paths[-1]))
    return changes


def imported_roots(groups, changes):
    prefixes = {f"skills/{group}/" for group in groups}
    entrypoints = {prefix + "SKILL.md" for prefix in prefixes}
    # Only Git's renamed entrypoint establishes a new group root. A removed
    # import does not imply that an unrelated newly added group replaces it.
    for change in changes:
        if (change["status"].startswith("R")
                and change["old_path"] in entrypoints
                and change["path"].endswith("/SKILL.md")):
            prefixes.add(change["path"][:-len("SKILL.md")])
    return tuple(prefixes)


def relevant_changes(lock, changes):
    roots = imported_roots(lock["skills"], changes)
    overlays = set(lock["overlays"])
    relevant = []
    for change in changes:
        paths = {change["old_path"], change["path"]}
        if any(path == "LICENSE" or path in overlays or path.startswith(roots) for path in paths):
            relevant.append(dict(change, overlay=bool(paths & overlays), license="LICENSE" in paths))
    # License and overlay changes need review even when ordinary paths are truncated.
    relevant.sort(key=lambda change: (not change["license"], not change["overlay"],
                                      change["old_path"], change["path"], change["status"]))
    return relevant


def fingerprint_marker(value):
    return f"<!-- material-sha256:{value} -->"


def safe_path(path):
    # Escape controls/bidi/invalid UTF-8, HTML, mentions and Markdown syntax before
    # bounding the rendered text. Inline HTML alone does not disable Markdown.
    text = json.dumps(path, ensure_ascii=True).replace("@", "\\u0040")
    escaped = html.escape(text, quote=False).translate(
        {ord(char): f"&#{ord(char)};" for char in "\\`*_[]!|{}():~#"})
    if len(escaped) > 240:
        escaped = escaped[:237]
        if escaped.rfind("&") > escaped.rfind(";"):
            escaped = escaped[:escaped.rfind("&")]
        escaped += "..."
    return "<code>" + escaped + "</code>"


def change_line(change):
    label = " (overlay review)" if change["overlay"] else ""
    label += " (license review)" if change["license"] else ""
    path = safe_path(change["old_path"])
    if change["path"] != change["old_path"]:
        path += " → " + safe_path(change["path"])
    return f"- {change['status']}: {path}{label}"


def summary_lines(relevant):
    if not relevant:
        return ["No relevant upstream drift remains; this tracking issue is resolved."]
    lines = [f"**{len(relevant)} relevant changed paths** (not all upstream changes).", "",
             f"Overlays affected: {sum(c['overlay'] for c in relevant)}; "
             f"upstream license changed: {'yes' if any(c['license'] for c in relevant) else 'no'}.", ""]
    lines.extend(change_line(change) for change in relevant[:MAX_PATHS])
    if len(relevant) > MAX_PATHS:
        lines.append(f"- {len(relevant) - MAX_PATHS} additional paths omitted from this bounded summary.")
    lines += ["", "Review the full immutable Git diff before explicitly updating the lock, imports,",
              "retained license and overlays. This check never imports or executes upstream code."]
    return lines


def build_report(lock, base, latest, changes):
    relevant = relevant_changes(lock, changes)
    # Deliberately omit latest: unrelated upstream commits must not notify again.
    material = json.dumps(relevant, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    fingerprint = hashlib.sha256(material.encode("ascii")).hexdigest()
    lines = [MARKER, fingerprint_marker(fingerprint), "", "## Cloudflare imported skill drift", "",
             f"Pinned source: [{base[:12]}]({UPSTREAM}/commit/{base})",
             f"Observed upstream HEAD: [{latest[:12]}]({UPSTREAM}/commit/{latest})",
             f"[Exact two-tree comparison]({UPSTREAM}/compare/{base}..{latest})", ""]
    lines.extend(summary_lines(relevant))
    return dict(drift=bool(relevant), count=len(relevant), base=base, latest=latest,
                fingerprint=fingerprint, body="\n".join(lines) + "\n")
