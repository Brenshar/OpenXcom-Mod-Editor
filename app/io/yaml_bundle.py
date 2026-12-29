from dataclasses import dataclass, field
import re
import sys
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import MarkedYAMLError
from ruamel.yaml.constructor import DuplicateKeyError

yaml = YAML()
yaml.preserve_quotes = True
yaml.width = 4096

DUPLICATE_KEY_LOAD_PATCH_VERSION = '1.22.0'

@dataclass
class LoadedFile:
    path: str
    mod_id: str
    mod_name: str
    order: int
    doc: CommentedMap
    raw_text: str = ""   # raw UTF-8 text of the file, for round-trip preservation
    entry_index: dict = field(default_factory=dict)  # section → SectionIndex
    has_duplicate_keys: bool = False
    duplicate_key_warning: str = ""


def _normalise_blank_only_lines(raw_text: str) -> str:
    """Strip spaces/tabs from blank-only lines before a parser retry.

    This does not rewrite YAML content, indentation on non-blank lines,
    comments, keys, or values. It only converts lines made entirely of spaces
    and tabs into physical blank lines. The original raw_text is still stored
    on LoadedFile for round-trip preservation.
    """
    out: list[str] = []
    for line in raw_text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        if body.strip(" \t") == "":
            if line.endswith("\r\n"):
                out.append("\r\n")
            elif line.endswith("\n"):
                out.append("\n")
            elif line.endswith("\r"):
                out.append("\r")
            else:
                out.append("")
        else:
            out.append(line)
    return "".join(out)



def _split_line_ending(line: str) -> tuple[str, str]:
    """Return (body_without_eol, original_eol)."""
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def _move_inline_comments_on_empty_value_keys(raw_text: str) -> str:
    """Parse-only workaround for ruamel comment-overlap on script-like keys.

    ruamel's round-trip parser can raise ``NotImplementedError: overlap in
    comment`` for a key that has no same-line value, carries an inline comment,
    and is followed by an indented implicit multiline scalar, e.g.::

        recolorItemSprite: # recolor sprite when primed
          var int temp;

    For parsing only, move the comment above the key::

        # recolor sprite when primed
        recolorItemSprite:
          var int temp;

    YAML semantics are unchanged and callers retain the original raw_text for
    save/round-trip preservation.  This is deliberately applied only after
    ruamel has already failed with the comment-overlap error.
    """
    out: list[str] = []
    changed = False
    # Match normal mapping keys whose value is empty except for an inline
    # comment.  Do not try to handle compact/list-entry mappings here; this
    # retry is for the script-hook shape that triggers ruamel's token overlap.
    pat = re.compile(r'^(?P<indent>[ \t]*)(?P<key>[A-Za-z_][\w.\-]*[ \t]*:[ \t]*)(?P<comment>#[^\r\n]*)$')

    for line in raw_text.splitlines(keepends=True):
        body, eol = _split_line_ending(line)
        m = pat.match(body)
        if not m:
            out.append(line)
            continue

        indent = m.group('indent')
        key_part = m.group('key').rstrip()
        comment = m.group('comment').rstrip()
        out.append(f"{indent}{comment}{eol}")
        out.append(f"{indent}{key_part}{eol}")
        changed = True

    return "".join(out) if changed else raw_text

def _looks_like_ruamel_comment_overlap(exc: BaseException) -> bool:
    """Return True for ruamel's comment-token overlap parser bug."""
    return isinstance(exc, NotImplementedError) and "overlap in comment" in str(exc)


def _line_from_exception(exc: BaseException) -> int | None:
    """Best-effort 1-based line number from ruamel exceptions/tokens."""
    mark = getattr(exc, "problem_mark", None)
    if mark is not None:
        try:
            return int(mark.line) + 1
        except Exception:
            pass

    # ``NotImplementedError: overlap in comment`` embeds ruamel CommentToken
    # values like ``line: 3002, col: 24``.  Token lines are 0-based internally.
    nums: list[int] = []
    for m in re.finditer(r"line:\s*(\d+)", str(exc)):
        try:
            nums.append(int(m.group(1)) + 1)
        except Exception:
            pass
    return min(nums) if nums else None


def _source_context(raw_text: str, line_no: int | None, radius: int = 4) -> str:
    if line_no is None:
        return ""
    lines = raw_text.splitlines()
    if not lines:
        return ""
    start = max(1, line_no - radius)
    end = min(len(lines), line_no + radius)
    width = len(str(end))
    out = ["Source context:"]
    for n in range(start, end + 1):
        marker = ">" if n == line_no else " "
        out.append(f"{marker} {n:{width}d}: {lines[n - 1]}")
    return "\n".join(out)


def _format_load_exception(
    path,
    raw_text: str,
    exc: BaseException,
    *,
    duplicate_retry: bool = False,
) -> RuntimeError:
    line_no = _line_from_exception(exc)
    header = "Could not load ruleset"
    if duplicate_retry:
        header += ", even with duplicate keys allowed"
    header += "."

    parts = [header, "", f"File:\n{path}"]
    if line_no is not None:
        parts.extend(["", f"Approx. Line {line_no}"])
    parts.extend(["", f"{type(exc).__name__}: {exc}"])

    context = _source_context(raw_text, line_no)
    if context:
        parts.extend(["", context])

    if _looks_like_ruamel_comment_overlap(exc):
        parts.extend([
            "",
            "This looks like ruamel.yaml's comment-overlap parser edge case:",
            "an inline comment on an empty-value key or adjacent indented blank/comment token",
            "overlaps with the following token, and the parser raises NotImplementedError",
            "before producing a normal YAML mark.",
        ])
    return RuntimeError("\n".join(parts))



def _new_retry_loader_like(loader: YAML) -> YAML:
    """Create a fresh ruamel loader with the flags this module relies on.

    ruamel parser/composer objects can retain state after an exception, so each
    retry uses a new YAML instance rather than reusing the one that just failed.
    """
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    try:
        y.allow_duplicate_keys = bool(getattr(loader, "allow_duplicate_keys", False))
    except Exception:
        pass
    return y

def _load_yaml_with_comment_overlap_retry(loader: YAML, raw_text: str) -> tuple[CommentedMap, str]:
    """Load YAML, retrying narrow parse-only comment-overlap workarounds.

    Returns ``(doc, retry_label)`` where retry_label is empty on the normal
    path.  Retry text is only used for parsing; callers still retain the
    original raw_text for round-trip safety.
    """
    try:
        return loader.load(raw_text) or CommentedMap(), ""
    except Exception as exc:
        if not _looks_like_ruamel_comment_overlap(exc):
            raise

        # First retry: older v59 workaround for indented blank-only lines.
        normalised = _normalise_blank_only_lines(raw_text)
        if normalised != raw_text:
            try:
                retry_loader = _new_retry_loader_like(loader)
                return retry_loader.load(normalised) or CommentedMap(), "blank-only-line normalisation"
            except Exception as retry_exc:
                if not _looks_like_ruamel_comment_overlap(retry_exc):
                    raise retry_exc

        # Second retry: move inline comments from empty-value keys to a preceding
        # comment line.  This handles OXCE script-hook entries such as:
        #   recolorItemSprite: # recolor sprite when primed
        #     var int temp;
        comment_moved = _move_inline_comments_on_empty_value_keys(normalised)
        if comment_moved == normalised:
            raise exc
        try:
            retry_loader = _new_retry_loader_like(loader)
            return retry_loader.load(comment_moved) or CommentedMap(), "inline comment moved above empty-value key"
        except DuplicateKeyError:
            # The parse-only comment move can get past ruamel's comment-overlap
            # composer crash and then expose a real duplicate-key condition later
            # in the same file.  Let that duplicate-key error bubble to the
            # caller so the normal duplicate-key fallback can re-run this same
            # comment-overlap retry with allow_duplicate_keys=True.
            raise
        except Exception:
            # Keep the original comment-overlap exception unless a retry succeeds
            # or reveals a DuplicateKeyError that the caller knows how to handle.
            # It is usually closest to the actual source of trouble.
            raise exc

def _load_allowing_duplicate_keys(raw_text: str):
    """Load YAML after a DuplicateKeyError.

    ruamel normally rejects duplicate mapping keys. Some OpenXcom mods contain
    them anyway and the game/mod tooling may tolerate them. Loading with
    allow_duplicate_keys=True lets the editor inspect the rest of the mod, but
    the parsed tree cannot represent both duplicate entries. Therefore files
    loaded this way are marked as duplicate-key files. In disposable-copy
    testing mode, the current round-trip save layer tries to reinsert raw
    duplicate-key blocks after dumping so force-save can continue finding
    unrelated formatter bugs.
    """
    yaml_dup = YAML()
    yaml_dup.preserve_quotes = True
    yaml_dup.width = 4096
    yaml_dup.allow_duplicate_keys = True
    doc, _retry_label = _load_yaml_with_comment_overlap_retry(yaml_dup, raw_text)
    return doc

def _format_duplicate_key_warning(path, exc: DuplicateKeyError) -> str:
    return (
        "Duplicate YAML key while loading ruleset.\n\n"
        f"File:\n{path}\n\n"
        f"{exc}"
    )

def _load_roundtrip_files_strict(file_specs, *, reader=None, texts=None, timings=None):
    from time import perf_counter
    yaml=reader or globals()['yaml']
    from .yaml_io import build_entry_index, ROUNDTRIP_PATCH_VERSION

    out = []

    for path, mod in file_specs:
        if texts is not None:raw_text=texts[str(path)]
        else:
            with open(path, "r", encoding="utf-8") as f:
                raw_text = f.read()
        parse_start=perf_counter()

        has_duplicate_keys = False
        duplicate_key_warning = ""

        try:
            doc, retry_label = _load_yaml_with_comment_overlap_retry(yaml, raw_text)
            if retry_label:
                print("\n" + "=" * 72, file=sys.stderr)
                print("RULESET COMMENT OVERLAP LOAD WORKAROUND", file=sys.stderr)
                print("=" * 72, file=sys.stderr)
                print(f"File:\n{path}\n", file=sys.stderr)
                print(
                    "ruamel.yaml raised NotImplementedError: overlap in comment. "
                    "The file was parsed with a narrow parse-only workaround: "
                    f"{retry_label}. Original raw text is still retained for round-trip preservation.",
                    file=sys.stderr,
                )
                print("=" * 72 + "\n", file=sys.stderr)

        except DuplicateKeyError as e:
            has_duplicate_keys = True
            duplicate_key_warning = _format_duplicate_key_warning(path, e)

            # Keep the detailed ruamel diagnostic visible in the command shell.
            print("\n" + "=" * 72, file=sys.stderr)
            print("RULESET DUPLICATE KEY WARNING", file=sys.stderr)
            print("=" * 72, file=sys.stderr)
            print(duplicate_key_warning, file=sys.stderr)
            print(f"\nThis file was loaded with duplicate keys allowed. TEMPORARY TESTING MODE can save it on disposable copies; {ROUNDTRIP_PATCH_VERSION} will attempt raw duplicate-key reinsertion after dump.",
                  file=sys.stderr)
            print("=" * 72 + "\n", file=sys.stderr)

            try:
                doc = _load_allowing_duplicate_keys(raw_text)
            except Exception as e2:
                raise _format_load_exception(path, raw_text, e2, duplicate_retry=True) from e2

        except MarkedYAMLError as e:
            raise _format_load_exception(path, raw_text, e) from e

        except Exception as e:
            raise _format_load_exception(path, raw_text, e) from e

        if not isinstance(doc, CommentedMap):
            from ruamel.yaml.comments import CommentedMap as CM
            doc = CM(doc or {})

        if timings is not None:timings['parse_ms']=(perf_counter()-parse_start)*1000
        lf = LoadedFile(str(path), mod.id, mod.name, mod.order, doc, raw_text)
        lf.has_duplicate_keys = has_duplicate_keys
        lf.duplicate_key_warning = duplicate_key_warning
        index_start=perf_counter()
        lf.entry_index = build_entry_index(raw_text)
        if timings is not None:timings['text_index_ms']=(perf_counter()-index_start)*1000
        out.append(lf)

    return out


class LoadBatch(list):
    """Successful sources only; failures retain diagnostics, never editable trees."""
    def __init__(self):
        super().__init__()
        self.failures = []


def load_roundtrip_files(file_specs, *, reader=None, tolerate_errors=False):
    if not tolerate_errors:
        return _load_roundtrip_files_strict(file_specs, reader=reader)
    out = LoadBatch()
    for path, mod in file_specs:
        try:
            # A failed ruamel loader cannot safely be reused for the next file.
            fresh = _new_retry_loader_like(reader or yaml)
            out.extend(_load_roundtrip_files_strict([(path, mod)], reader=fresh))
        except Exception as exc:
            message = str(exc) if isinstance(exc, RuntimeError) else f"{path}\n{type(exc).__name__}: {exc}"
            out.failures.append((str(path), message))
            from ..diagnostics import record
            record('load_file_failed', source_file=str(path), error=message)
    return out
