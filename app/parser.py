import re
from dataclasses import dataclass
from pathlib import Path


_EPISODE_RE = re.compile(
    r"(?:s\s*(\d{1,2})\s*[._ -]*e\s*(\d{1,3})|(\d{1,2})x(\d{1,3})|\bseason\s*(\d{1,2})\b.*\bepisode\s*(\d{1,3})\b)",
    re.IGNORECASE,
)
_SEASON_FOLDER_RE = re.compile(r"(?:^|[/\\])(?:season|s)[ ._-]*(\d{1,2})(?:[/\\]|$)", re.IGNORECASE)
_EPISODE_ONLY_RE = re.compile(r"(?:^|[^a-z0-9])(?:episode|ep)[ ._-]*(\d{1,3})(?:[^0-9]|$)", re.IGNORECASE)
_NUMERIC_EPISODE_RE = re.compile(r"^(?:e|ep)?[ ._-]*(\d{1,3})(?:[ ._-]*v\d+)?(?:[ ._-]*(?:end|final))?$", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?:^|[ (.\-_])(19\d{2}|20\d{2})(?:$|[ ).\-_])")


@dataclass(frozen=True)
class EpisodeInfo:
    series_title: str
    season_number: int | None
    episode_number: int | None


@dataclass(frozen=True)
class MovieInfo:
    title: str
    year: int | None


def clean_name(value: str) -> str:
    value = re.sub(r"[._]+", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip(" -")


def parse_episode(relative_path: str) -> EpisodeInfo | None:
    path = Path(relative_path)
    filename = path.stem
    match = _EPISODE_RE.search(relative_path)

    season: int | None = None
    episode: int | None = None
    if match:
        groups = match.groups()
        if groups[0] is not None:
            season, episode = int(groups[0]), int(groups[1])
        elif groups[2] is not None:
            season, episode = int(groups[2]), int(groups[3])
        else:
            season, episode = int(groups[4]), int(groups[5])

    if season is None:
        folder_match = _SEASON_FOLDER_RE.search("/" + relative_path.replace("\\", "/") + "/")
        if folder_match:
            season = int(folder_match.group(1))

    if episode is None:
        episode_match = _EPISODE_ONLY_RE.search(filename)
        if episode_match:
            episode = int(episode_match.group(1))
        elif season is not None:
            numeric_match = _NUMERIC_EPISODE_RE.match(clean_name(filename))
            if numeric_match:
                episode = int(numeric_match.group(1))

    if season is None and episode is None:
        return None

    parts = path.parts
    series_title: str | None = None

    if len(parts) > 1:
        candidate_index = len(parts) - 2
        candidate = parts[candidate_index]
        season_folder_match = re.fullmatch(r"(?:season|s)[ ._-]*\d{1,2}", candidate, re.IGNORECASE)
        if len(parts) > 2 and not season_folder_match:
            series_title = clean_name(candidate)
        elif len(parts) > 2:
            series_title = clean_name(parts[candidate_index - 1])

    if series_title is None:
        if match:
            prefix = relative_path[: match.start()].replace("\\", "/").rstrip("/")
            prefix_parts = [part for part in prefix.split("/") if part]
            if prefix_parts:
                series_title = clean_name(prefix_parts[-1])
        if not series_title:
            series_title = clean_name(filename)
            series_title = re.sub(
                r"(?i)\b(?:s\s*\d{1,2}\s*[._ -]*e\s*\d{1,3}|\d{1,2}x\d{1,3}|episode\s*\d{1,3}|ep\s*\d{1,3}).*$",
                "",
                series_title,
            ).strip(" .-_")

    if not series_title:
        return None

    return EpisodeInfo(series_title=clean_name(series_title), season_number=season, episode_number=episode)


def parse_movie(relative_path: str) -> MovieInfo:
    filename = Path(relative_path).stem
    title = clean_name(filename)
    year_match = _YEAR_RE.search(title)
    year = int(year_match.group(1)) if year_match else None
    if year_match:
        title = title[: year_match.start()].strip(" .-_")
    title = re.sub(r"\b(1080p|720p|2160p|4k|bluray|web.?dl|x264|x265|h264|h265|hevc)\b.*$", "", title, flags=re.IGNORECASE).strip(" .-_")
    return MovieInfo(title=title or clean_name(filename), year=year)
