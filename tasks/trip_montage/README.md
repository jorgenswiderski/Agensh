# A film of a trip

An Agensh team that turns a folder of trip photos and clips into a film, edited with the command-line versions of
the ArtCraft apps (FilmCraft, EffectCraft, SoundCraft, LightCraft) and ffmpeg. The prompts say what the film is
for and what a great one looks like; how the team makes it is the team's business.

| Path | What it is |
|---|---|
| `prompts/` | The brief, what the team has, and the few limits it works in |
| `scripts/index_media.py` | Indexes the folder on the host: previews, contact sheets, frames, likely copies, transcripts. Sends none of it anywhere; the first run downloads the speech model |
| `scripts/montage.py` | The runner: `plan`, `prepare`, `run`, or `all`. It builds on DeepSWE's (`tasks/deepswe/scripts/`) |
| `skill_pack.py` | The skills around the workers: deadline reminders and nudges |
| `docker/Dockerfile.base`, `seed/` | The image the workers edit in, and the repository they start from |

## Making one

You need Docker without `sudo`, `uv`, `ffmpeg`, `exiftool`, and a [Claude sign-in for Agensh](../../REPRODUCE.md#on-your-own-claude-subscription).
From the repository root:

```bash
FILM=~/Videos/my-trip
mkdir -p $FILM/music $FILM/media                       # songs you want in it; may stay empty
# The workers are another user, so they need files anyone can read. On btrfs or XFS this copy takes no space.
cp -aL --reflink=auto ~/Pictures/my-trip/. $FILM/media/ && chmod -R a+rX $FILM/media $FILM/music
uv run --script tasks/trip_montage/scripts/index_media.py $FILM/media $FILM/index --utc-offset 9   # the trip was at UTC+9

cp tasks/trip_montage/configs/montage.example.json tasks/trip_montage/configs/my-trip.local.json   # then edit it
uv run --project tasks/deepswe python -m tasks.trip_montage.scripts.montage all tasks/trip_montage/configs/my-trip.local.json
```

`run` prints where to watch the team (Gitea and Mattermost, on this computer only). The film is
`final/film.mp4` in `shared_dir`; it is replaced whenever the team has a better one, and Ctrl-C keeps the last.
Every run needs a new `run_dir` and an empty `shared_dir`. If another film was still being made, start
yours later with `run` in place of `all`.

The indexer never changes or deletes a file: it wants a new or empty folder each time. After adding photos, or an
interrupted run, index into another one, and give the earlier one with `--transcripts` to keep the transcripts it has.
Then point `index_dir` at the new one.

## What to know

- **What leaves your computer:** whatever the workers read goes to Anthropic, on your own plan: previews, frames,
  transcripts, file details, and any original photo they open. The workers can reach nothing else outside.
- **What can be changed:** the trip, the index and the music are mounted read-only. Only `shared_dir` is writable,
  by any user of this computer who can reach it.
- **What is indexed:** JPEG, PNG, MP4 and MOV. The indexer says what it left out; convert HEIC and RAW photos first.
- **Paths:** everything is mounted at its path on the host, so a FilmCraft project the team saved opens on it.
- **Memory:** `worker_memory_mb` is each worker's limit, not what it takes. A full 1080p render in FilmCraft
  took about 2 GB, so the team renders full-length versions one at a time.
- **Limits of the team:** Claude sees images but not video or sound. The index gives it frames and transcripts.
- **Music:** the team composes it, with FluidSynth and sampled instruments. It can use songs from `music_dir` if you
  put some there. The instruments' licences allow this; MuldjordKit (drums) and the upright piano ask for credit (CC BY)
  if you publish the film.
