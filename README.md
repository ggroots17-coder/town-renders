# town-renders

A drop box between Claude and your PC. Claude stages a video in the cloud and puts it here; a small watcher
program on your PC downloads it and renders it with your town-story-engine, by itself, even overnight.

## For you (the PC side)

1. Download `watcher/town_renders_watcher.py` and `watcher/start_watcher.bat` from this repository
   (or the copies Claude sent you).
2. Put both files in your **town-story-engine** folder, next to `make_video.py`.
3. Before bed, double-click **start_watcher.bat** and leave its window open.

That's it. Every 5 minutes it checks for new videos and renders each one with
`python make_video.py final <name>`. Finished videos land in **`finished_videos\<name>.mp4`**
(and, as always, in `bounce\clips\<name>\out.mp4`).

- **Keep the PC on.** While the window is open the watcher asks Windows not to sleep. If it's a laptop,
  plug it in and don't close the lid.
- **What happened?** Open `town_renders_log.txt`. A failed render has its full output in
  `town_renders_logs\<name>.txt`.
- **Render one again:** `python town_renders_watcher.py --forget <name>`, then start the watcher.
- **Stop it:** close the window, or press Ctrl+C in it.
- It needs nothing extra installed: only the Python your engine already uses.

### Only if this repository is private

A public repository needs no sign-in. If you make it private, the watcher needs a GitHub token:

1. On GitHub: your picture > **Settings** > **Developer settings** > **Fine-grained tokens** > **Generate new token**.
2. Repository access: **Only select repositories** > `town-renders`. Permissions: **Contents: Read-only**.
3. Open `keys.env` in your town-story-engine folder and add one line: `TOWN_RENDERS_TOKEN=` followed by the token.
   Never paste it into a chat.

Optional: give the token **Contents: Read and write** instead, and the watcher also uploads each finished video
(up to 45 MB) to `renders/<name>.mp4` here, so Claude can check it.

## For Claude sessions (the cloud side)

To send a video to the PC:

1. Stage and check it in town-story-engine as usual (`make_video.py check <name>` shows 0 problems), with the
   narration, `timings.json` and music already made, so `final` needs no voice or API calls.
2. Zip it **with paths starting at the engine folder**:
   `bounce/clips/<name>/...` plus any new or changed engine files at their real paths
   (e.g. `bounce/render/setlib/...`, `assets/avatars_classic/<char>/...`, `avatars_classic/<char>.json`).
   Leave out `out.mp4`, frame folders and other render leftovers. Keep the zip under 95 MB.
3. Name it `<name>.zip`, where `<name>` is exactly the clip folder name (letters, numbers, `_`, `-`).
4. Commit it to `incoming/<name>.zip` on **any branch** of this repository and push. The watcher looks at
   `incoming/` on every branch.

What the watcher does with it:

- Renders each zip once, remembered by its content. Push a changed zip with the same name and it renders again.
- Unpacks over the engine folder. Engine files the zip replaces are backed up first to `town_renders_backup/`.
  It never replaces `keys.env`, `settings.json` or itself, and refuses zips with unsafe paths or no
  `bounce/clips/<name>/` folder.
- If the user set a write token, the finished video appears at `renders/<name>.mp4` on the same branch.
  Otherwise ask the user how it looks.

```
incoming/   <name>.zip   videos waiting to be rendered on the PC
renders/    <name>.mp4   finished videos uploaded back (only with a write token)
watcher/    the watcher script and its start button
```
