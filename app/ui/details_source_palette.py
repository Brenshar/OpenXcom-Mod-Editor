from __future__ import annotations

from os.path import normcase, normpath
from typing import Any, Iterable


DETAILS_SOURCE_PALETTE_VERSION = "v1.30.0"


def _source_identity(path: str) -> str:
    """Normalize one physical source identity without requiring the file to exist."""
    raw = str(path or "").strip()
    if not raw:
        return ""
    if raw.startswith("<builtin:"):
        return raw.casefold()
    return normcase(normpath(raw))


def allocate_details_source_colors(
    report: Any,
    palette: Iterable[str],
) -> tuple[dict[str, str], list[str]]:
    """Assign Visual Details colours by stable source position.

    Colour still represents the physical source.  ``source_position`` only
    determines which palette slot a newly encountered source should receive:

    * absent positions leave their palette slots unused;
    * a source already coloured at an earlier position keeps that colour, so
      the later position's slot is skipped rather than carried forward;
    * a new source uses its positional colour when available;
    * if that colour is already occupied, any still-unused Details colour is
      used before the palette is reused;
    * after all colours are in use, the positional colour may be reused.

    Only exact clickable segments participate, matching the existing Details
    legend/link contract.  Unannotated legacy segments receive fallback slots
    after the highest annotated position rather than compacting earlier gaps.
    """
    colors = tuple(str(color) for color in palette if str(color))
    if not colors:
        return {}, []

    source_segments: list[tuple[str, str, int]] = []
    highest_position = -1
    for line in getattr(report, "lines", ()):
        for segment in getattr(line, "segments", ()):
            if getattr(segment, "source_kind", "") == "vanilla":
                continue
            path = str(getattr(segment, "source_path", "") or "")
            hunk = getattr(segment, "source_hunk", None)
            if not path or not hunk:
                continue
            try:
                position = int(getattr(segment, "source_position", -1))
            except Exception:
                position = -1
            if position >= 0:
                highest_position = max(highest_position, position)
            source_segments.append((path, _source_identity(path), position))

    fallback_position = highest_position + 1
    color_by_identity: dict[str, str] = {}
    originals_by_identity: dict[str, list[str]] = {}
    ordered_identities: list[str] = []
    used_colors: set[str] = set()

    for path, identity, position in source_segments:
        if not identity:
            continue
        originals = originals_by_identity.setdefault(identity, [])
        if path not in originals:
            originals.append(path)
        if identity in color_by_identity:
            continue
        if position < 0:
            position = fallback_position
            fallback_position += 1

        positional_color = colors[position % len(colors)]
        if positional_color not in used_colors:
            chosen = positional_color
        else:
            chosen = next(
                (color for color in colors if color not in used_colors),
                positional_color,
            )

        color_by_identity[identity] = chosen
        ordered_identities.append(identity)
        used_colors.add(chosen)

    path_colors: dict[str, str] = {}
    ordered_paths: list[str] = []
    for identity in ordered_identities:
        originals = originals_by_identity.get(identity, ())
        if not originals:
            continue
        ordered_paths.append(originals[0])
        color = color_by_identity[identity]
        for original in originals:
            path_colors[original] = color
    return path_colors, ordered_paths
