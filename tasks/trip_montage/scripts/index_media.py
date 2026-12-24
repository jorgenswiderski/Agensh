#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=11", "faster-whisper>=1.1"]
# ///
"""Index a folder of trip photos and clips for a team of agents that can look at images but cannot
watch video or hear sound. Runs on the host, before a run, and sends none of it anywhere (the first run downloads
the speech model).

    index_media.py SOURCE OUTPUT --utc-offset HOURS [--transcripts EARLIER_OUTPUT | --no-speech]

OUTPUT, a new or empty folder, gets:
  index.json            every photo and clip in the order it was taken, with its id (P001, C01), path relative to
                        SOURCE, time, camera, place, size, and the ids it looks like a copy of
  photos/P001.jpg       a preview of each photo
  photo-sheets/*.jpg    contact sheets of the photos, labelled with their ids
  clips/C01/sheet-*.jpg frames of each clip, labelled with their time in seconds
  clips/C01/speech.json what is said in it, with times
Nothing that exists is changed or deleted. Transcripts take the longest, so after an interrupted run, or a change to
SOURCE, index into another OUTPUT and name the earlier one with --transcripts: a clip that is still the same file
keeps its own.
"""

from __future__ import annotations

import argparse
import collections
from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFont, ImageOps

PHOTOS = {".jpg", ".jpeg", ".png"}
CLIPS = {".mp4", ".mov"}
Image.MAX_IMAGE_PIXELS = None  # the owner's own photos: a large panorama is no attack
SHEET_COLUMNS, SHEET_ROWS, CELL = 5, 5, 384
# Copies differ in size and compression, so they are found by looks: the most bits two hashes may differ in.
SAME_LOOK_BITS = 4


def run(*command) -> str:
    return subprocess.run([str(part) for part in command], check=True, capture_output=True, text=True).stdout


def read_metadata(source: Path) -> dict[str, dict]:
    # It exits with 1 when any one file is empty or damaged, and still describes the others.
    done = subprocess.run(["exiftool", "-q", "-r.", "-n", "-json", "-DateTimeOriginal", "-CreateDate", "-Model",
                           "-GPSLatitude", "-GPSLongitude", str(source)],
                          capture_output=True, text=True, errors="replace")
    if done.returncode not in (0, 1):
        raise SystemExit("exiftool failed: " + done.stderr[-500:])
    rows = json.loads(done.stdout or "[]")
    return {os.path.realpath(row["SourceFile"]): row for row in rows}


def taken_at(path: Path, row: dict, clip: bool, offset: datetime.timedelta) -> tuple[str | None, str]:
    """Local time and where it came from. Phones write a clip's CreateDate in UTC and a photo's in local time."""
    name = path.name
    for pattern, shift in ((r"PXL_(\d{8})_(\d{6})", offset), (r"^(\d{8})_(\d{6})(?!\d)", datetime.timedelta())):
        if match := re.search(pattern, name):
            try:
                moment = datetime.datetime.strptime("".join(match.groups()), "%Y%m%d%H%M%S")
                return (moment + shift).isoformat(), "name"
            except (ValueError, OverflowError):  # other digits, not a time
                pass
    value = str((None if clip else row.get("DateTimeOriginal")) or row.get("CreateDate") or "")[:19]
    try:
        moment = datetime.datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
        return (moment + offset if clip else moment).isoformat(), "metadata"
    except (ValueError, OverflowError):
        pass
    # WhatsApp strips the metadata: its names have the day it was sent, or the moment in milliseconds.
    if match := re.search(r"-(\d{8})-WA", name):
        try:
            return datetime.datetime.strptime(match[1], "%Y%m%d").isoformat(), "sent-day"
        except ValueError:
            pass
    if match := re.search(r"(?<!\d)(1[6-9]\d{11})(?!\d)", name):
        moment = datetime.datetime.fromtimestamp(int(match[1]) / 1000, datetime.timezone.utc).replace(tzinfo=None)
        return (moment + offset).isoformat(), "sent"
    return None, "unknown"


def look(image: Image.Image) -> int:
    small = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS).tobytes()
    return sum((small[row * 9 + col] > small[row * 9 + col + 1]) << (row * 8 + col)
               for row in range(8) for col in range(8))


def sheet(cells: list[tuple[str, Image.Image]], target: Path) -> None:
    font = ImageFont.load_default(size=26)
    rows = -(-len(cells) // SHEET_COLUMNS)
    canvas = Image.new("RGB", (SHEET_COLUMNS * CELL, rows * CELL), "black")
    draw = ImageDraw.Draw(canvas)
    for number, (label, image) in enumerate(cells):
        x, y = number % SHEET_COLUMNS * CELL, number // SHEET_COLUMNS * CELL
        fitted = ImageOps.contain(image, (CELL - 4, CELL - 4))
        canvas.paste(fitted, (x + (CELL - fitted.width) // 2, y + (CELL - fitted.height) // 2))
        draw.rectangle((x, y, x + draw.textlength(label, font=font) + 10, y + 32), fill="black")
        draw.text((x + 5, y), label, fill="yellow", font=font)
    target.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(target, quality=82)


def index_photo(entry: dict, source: Path, output: Path) -> None:
    with Image.open(source / entry["path"]) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
    entry["width"], entry["height"], entry["look"] = image.width, image.height, look(image)
    image.thumbnail((1280, 1280))
    preview = output / "photos" / (entry["id"] + ".jpg")
    preview.parent.mkdir(parents=True, exist_ok=True)
    image.save(preview, quality=85)


def index_clip(entry: dict, source: Path, output: Path) -> None:
    path, folder = source / entry["path"], output / "clips" / entry["id"]
    probe = json.loads(run("ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path))
    video = next(stream for stream in probe["streams"] if stream["codec_type"] == "video")
    entry["seconds"] = round(float(probe["format"]["duration"]), 2)
    entry["sound"] = any(stream["codec_type"] == "audio" for stream in probe["streams"])
    top, bottom = video["avg_frame_rate"].split("/")
    entry["fps"] = round(int(top) / int(bottom), 2) if int(bottom) else None
    # Two frames a second show how a short clip moves; a long one still fits on three sheets.
    rate = min(2.0, 3 * SHEET_COLUMNS * SHEET_ROWS / max(entry["seconds"], 0.5))
    with tempfile.TemporaryDirectory() as temporary:
        run("ffmpeg", "-v", "error", "-i", path, "-vf", f"fps={rate:.4f},scale={CELL}:{CELL}"
            ":force_original_aspect_ratio=decrease", "-q:v", "3", Path(temporary) / "%05d.jpg")
        frames = [(f"{number / rate:.1f}s", Image.open(name).convert("RGB"))
                  for number, name in enumerate(sorted(Path(temporary).iterdir()))]
    if not frames:
        raise ValueError("no frames")
    # As it is shown, after the rotation its metadata asks for.
    entry["upright"] = frames[0][1].height > frames[0][1].width
    entry["width"], entry["height"] = sorted((video["width"], video["height"]), reverse=not entry["upright"])
    entry["look"] = look(frames[len(frames) // 2][1])
    size = SHEET_COLUMNS * SHEET_ROWS
    entry["sheets"] = []
    for number, start in enumerate(range(0, len(frames), size), 1):
        sheet(frames[start:start + size], folder / f"sheet-{number}.jpg")
        entry["sheets"].append(f"clips/{entry['id']}/sheet-{number}.jpg")


def mark_copies(entries: list[dict]) -> None:
    """Name the entry each likely copy repeats: the largest of those that look alike is the one to use."""
    ranked = sorted((entry for entry in entries if "look" in entry),
                    key=lambda entry: (-entry["width"] * entry["height"], entry["id"]))
    kept: list[dict] = []
    for entry in ranked:
        for other in kept:
            alike = bin(entry["look"] ^ other["look"]).count("1") <= SAME_LOOK_BITS
            if alike and entry["kind"] == other["kind"] and (
                    entry["kind"] == "photo" or abs(entry["seconds"] - other["seconds"]) < 1):
                entry["copy_of"] = other["id"]
                break
        else:
            kept.append(entry)
    for entry in entries:
        entry.pop("look", None)


def origin_of(entry: dict, source: Path) -> list:
    file = (source / entry["path"]).stat()
    return [entry["path"], file.st_size, file.st_mtime_ns]


def words(speech: dict) -> list[str]:
    return [line["text"] for line in speech["lines"]]


def read_transcripts(earlier: Path) -> dict[tuple, dict]:
    """By the file each was made of: ids follow the order of the files, so another run may give them to others."""
    found = {}
    for path in earlier.glob("clips/C*/speech.json"):
        try:
            speech = json.loads(path.read_text())
            words(speech)
            found[tuple(speech["source"])] = speech
        except (OSError, ValueError, KeyError, TypeError):  # cut short when that run was: made again
            pass
    return found


def transcribe(entries: list[dict], source: Path, output: Path, earlier: dict[tuple, dict]) -> None:
    from faster_whisper import WhisperModel
    import numpy
    model, carried, left = None, 0, []

    def keep(entry: dict, speech: dict) -> None:
        (output / "clips" / entry["id"] / "speech.json").write_text(json.dumps(speech, ensure_ascii=False, indent=1))
        entry["speech"] = words(speech)

    # First, so that this run has them too if it is interrupted.
    for entry in entries:
        if entry.get("sound") and not {"copy_of", "unreadable"} & set(entry):
            origin = origin_of(entry, source)
            if speech := earlier.get(tuple(origin)):
                keep(entry, speech)
                carried += 1
            else:
                left.append((entry, origin))
    print(f"{carried} transcripts taken from the earlier index, {len(left)} clips to transcribe.", flush=True)
    for entry, origin in left:
        # Decoded here: the library's own decoder fails with some releases of PyAV.
        sound = subprocess.run(["ffmpeg", "-v", "error", "-i", str(source / entry["path"]), "-vn", "-ac", "1",
                                "-ar", "16000", "-f", "f32le", "-"], capture_output=True)
        if sound.returncode:
            entry["sound_unreadable"] = sound.stderr.decode(errors="replace")[-200:]
            continue
        model = model or WhisperModel("large-v3-turbo", device="cpu", compute_type="int8",
                                      cpu_threads=max(4, (os.cpu_count() or 8) // 2))
        segments, info = model.transcribe(numpy.frombuffer(sound.stdout, numpy.float32), vad_filter=True)
        speech = dict(source=origin, language=info.language, lines=[
            dict(start=round(part.start, 1), end=round(part.end, 1), text=part.text.strip()) for part in segments])
        keep(entry, speech)


def main() -> None:
    parser = argparse.ArgumentParser(description="Index trip photos and clips for a montage team.")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--utc-offset", type=float, required=True, help="the trip's local time, in hours from UTC")
    speech = parser.add_mutually_exclusive_group()
    speech.add_argument("--transcripts", type=Path, help="an earlier OUTPUT, to take the transcripts it has from")
    speech.add_argument("--no-speech", action="store_true", help="skip the transcripts")
    args = parser.parse_args()
    source, output = args.source.expanduser().resolve(), args.output.expanduser().resolve()
    if not source.is_dir():
        parser.error(f"SOURCE is not a folder: {source}")
    if output.is_relative_to(source):
        parser.error("OUTPUT must be outside SOURCE")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        parser.error(f"OUTPUT must be a new or empty folder: {output}")
    if not -12 <= args.utc_offset <= 14:
        parser.error("--utc-offset must be between -12 and 14")
    if args.transcripts and not (args.transcripts.expanduser() / "clips").is_dir():
        parser.error(f"--transcripts must be an earlier OUTPUT: {args.transcripts}")
    metadata, offset = read_metadata(source), datetime.timedelta(hours=args.utc_offset)
    entries, left_out = [], collections.Counter()

    def closed(_error: OSError) -> None:
        left_out["that could not be opened"] += 1

    found = []
    for folder, folders, names in os.walk(source, onerror=closed):
        found += [Path(folder) / name for name in names]
        left_out["linked folders"] += sum(os.path.islink(os.path.join(folder, name)) for name in folders)
    for path in sorted(found):
        kind = {**dict.fromkeys(PHOTOS, "photo"), **dict.fromkeys(CLIPS, "clip")}.get(path.suffix.lower())
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                continue
        except OSError as error:
            closed(error)
            continue
        try:
            str(path).encode()
        except UnicodeEncodeError:
            left_out["with a name that is not UTF-8"] += 1
            continue
        if not kind:
            left_out[path.suffix.lower() or path.name] += 1
            continue
        row = metadata.get(os.path.realpath(path), {})
        taken, basis = taken_at(path, row, kind == "clip", offset)
        entry = dict(kind=kind, path=str(path.relative_to(source)), folder=path.relative_to(source).parts[0],
                     taken=taken, taken_from=basis)
        place = [row.get("GPSLatitude"), row.get("GPSLongitude")]
        if all(isinstance(part, (int, float)) for part in place) and any(place):
            entry["place"] = [round(part, 4) for part in place]
        entries.append(entry)
    if not entries:
        parser.error(f"SOURCE has no photos or clips this can index: {source}")
    try:  # reading the metadata takes a while: something else may have written there since
        for name in ("photos", "photo-sheets", "clips"):
            (output / name).mkdir(parents=True)
    except FileExistsError:
        parser.error(f"Something else is writing in OUTPUT: {output}")
    entries.sort(key=lambda entry: (entry["taken"] or "9999", entry["path"]))
    counts = dict(photo=0, clip=0)
    for entry in entries:
        counts[entry["kind"]] += 1
        entry["id"] = f"P{counts['photo']:03d}" if entry["kind"] == "photo" else f"C{counts['clip']:02d}"

    def index(entry: dict) -> None:
        try:
            (index_photo if entry["kind"] == "photo" else index_clip)(entry, source, output)
        except Exception as error:  # whatever is wrong with one file, the others are indexed
            entry["unreadable"] = f"{type(error).__name__}: {error}"[:200]

    with ThreadPoolExecutor(max_workers=max(2, (os.cpu_count() or 4) // 2)) as pool:
        list(pool.map(index, entries))
    mark_copies(entries)
    photos = [entry for entry in entries if entry["kind"] == "photo" and not {"copy_of", "unreadable"} & set(entry)]
    size = SHEET_COLUMNS * SHEET_ROWS
    for number, start in enumerate(range(0, len(photos), size), 1):
        sheet([(entry["id"], Image.open(output / "photos" / (entry["id"] + ".jpg")))
               for entry in photos[start:start + size]], output / f"photo-sheets/sheet-{number:02d}.jpg")
        for entry in photos[start:start + size]:
            entry["sheet"] = f"photo-sheets/sheet-{number:02d}.jpg"

    def save(mode: str) -> None:
        with (output / "index.json").open(mode) as file:
            file.write(json.dumps(entries, ensure_ascii=False, indent=1) + "\n")

    save("x")  # fails if something else put one there meanwhile
    print(f"Indexed {counts['photo']} photos and {counts['clip']} clips; "
          f"{sum('copy_of' in entry for entry in entries)} look like copies, "
          f"{sum('unreadable' in entry for entry in entries)} could not be read.", flush=True)
    if left_out := +left_out:
        print("Not indexed:", ", ".join(f"{count} {kind}" for kind, count in left_out.most_common()),
              flush=True)
    if not args.no_speech:
        transcribe([entry for entry in entries if entry["kind"] == "clip"], source, output,
                   read_transcripts(args.transcripts.expanduser()) if args.transcripts else {})
        save("w")
        print(f"Transcribed; {sum(bool(entry.get('speech')) for entry in entries)} clips have speech.")


if __name__ == "__main__":
    main()
