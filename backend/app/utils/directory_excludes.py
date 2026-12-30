"""Compile watched-directory exclusions into absolute restic filters."""

import os
from fnmatch import fnmatchcase
from functools import cache


_LEGACY_SUGGESTED_SETS = (
    ("*.log",),
    ("*.log", "cache/"),
    ("*.log", "cache/", "thumbs/"),
)


def clear_legacy_suggested_patterns(patterns):
    """Match schema 10's exact legacy arrays, before normalization."""
    if isinstance(patterns, list) and all(isinstance(pattern, str) for pattern in patterns):
        if tuple(sorted(patterns)) in _LEGACY_SUGGESTED_SETS:
            return []
    return patterns


def normalize_directory_patterns(patterns: list[str]) -> list[str]:
    """Accept positive relative glob patterns, never parent traversal or negation.

    Keep trailing slashes for display and the optional './' anchor. Restic
    treats file and directory names alike. Limit the syntax to well-defined
    literals, *, ? and whole-component **, avoiding malformed Go glob classes.
    """
    if not isinstance(patterns, list):
        raise ValueError("Directory exclusions must be a list of strings")
    result = []
    for raw in patterns:
        if not isinstance(raw, str) or any(ord(c) < 32 or ord(c) == 127 for c in raw):
            raise ValueError("Directory exclusions must be strings without control characters")
        pattern = raw.strip()
        if not pattern:
            continue
        relative = pattern.removeprefix("./").rstrip("/")
        parts = relative.split("/")
        if (
            pattern.startswith(("/", "!"))
            or relative.startswith("!")
            or any(part in ("", ".", "..") for part in parts)
            or any(c in relative for c in "\\[]")
            or any("**" in part and part != "**" for part in parts)
            or all(part == "**" for part in parts)
        ):
            raise ValueError(f"Invalid directory exclusion {raw!r}: use relative positive patterns (*, ?, **)")
        if pattern not in result:
            result.append(pattern)
    return result


def scoped_directory_excludes(path: str, patterns: list[str]) -> list[str]:
    """Anchor filters to the literal source path, not sibling directories.

    A bare name matches at any depth; './name' and paths with a slash
    (other than a trailing slash) start at the watched root. Restic checks
    absolute path prefixes during traversal. Explicit source arguments also
    need filtering with ``filter_explicit_sources``.
    """
    patterns = normalize_directory_patterns(patterns)
    if not patterns:
        return []
    root = _normalized_absolute(path)
    # Escape glob metacharacters in the directory name itself (Go filepath.Match).
    root = "".join("\\" + c if c in "\\[]*?" else c for c in root).rstrip("/")
    result = []
    for pattern in patterns:
        relative = "/".join(_relative_parts(pattern))
        result.append(f"{root}/{relative}")
    return list(dict.fromkeys(result))


def _normalized_absolute(path: str) -> str:
    if not os.path.isabs(path) or any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise ValueError(f"Invalid watched directory path: {path!r}")
    return "/" + os.path.normpath(path).lstrip("/")


def _relative_parts(pattern: str) -> tuple[str, ...]:
    relative = pattern.removeprefix("./").rstrip("/")
    if not pattern.startswith("./") and "/" not in relative:
        relative = "**/" + relative
    return tuple(relative.split("/"))


def _matches_prefix(pattern: tuple[str, ...], path: tuple[str, ...]) -> bool:
    """Match the supported restic glob subset against a path or its ancestor."""

    @cache
    def match(i: int, j: int) -> bool:
        if i == len(pattern):
            return True
        if pattern[i] == "**":
            return match(i + 1, j) or (j < len(path) and match(i, j + 1))
        return j < len(path) and fnmatchcase(path[j], pattern[i]) and match(i + 1, j + 1)

    return match(0, 0)


def filter_explicit_sources(paths: list[str], watched_rules: list[tuple[str, list[str]]]) -> list[str]:
    """Do not hand restic an explicitly excluded source.

    Restic 0.20 skips filters for explicitly named targets, even though its
    traversal honors them. Remove sources matched by a watched-directory
    filter (including descendants of a matching entry) before invoking it.
    Other sources keep their original order and spelling.
    """
    rules = []
    for root, patterns in watched_rules:
        normalized = normalize_directory_patterns(patterns)
        if normalized:
            rules.append((_normalized_absolute(root).rstrip("/"), [_relative_parts(p) for p in normalized]))
    if not rules:
        return paths.copy()
    result = []
    for path in paths:
        candidate = _normalized_absolute(path)
        excluded = False
        for root, patterns in rules:
            if not candidate.startswith(root + "/") or candidate == root or candidate == "/":
                continue
            relative = tuple(candidate[len(root) + 1 :].split("/"))
            if any(_matches_prefix(pattern, relative) for pattern in patterns):
                excluded = True
                break
        if not excluded:
            result.append(path)
    return result
