# Halo (MartinEnigma2)

A minimal Enigma2 image for the Zgemma H7S on openATV 8.0: the Halo plugin (`src/plugin/Halo/`, Python), the skin (`src/skin/Halo/`) and the build tooling. See README.md for the layout.

## Conventions and checks

- Python here is indented with tabs and uses camelCase names, like Enigma2. Match it.
- `python3 -m unittest discover -s tests` runs the tests (Enigma2 stand-ins live in `tests/test_smoke.py`). Run them before every commit.
- `python3 tools/preview.py` renders the Home and TV Guide screens to `out/preview/` without a box (needs Pillow).

## The development box

A box is on the LAN at `192.168.11.244` (OpenWebif on port 80). Use `tools/boxview.py` to see what's on screen and to drive it:

```sh
export BOXVIEW_HOST=192.168.11.244
python3 tools/boxview.py shot                      # prints the PNG path; Read it to see the screen
python3 tools/boxview.py key menu right ok --shot  # press keys, then screenshot
python3 tools/boxview.py record -s 10 --fps 2      # frames + MP4 under out/boxview/record-*/
python3 tools/boxview.py info                      # current channel / standby as JSON
```

- To look at a video, Read some of the JPEG frames in the `out/boxview/record-*` folder: you can't view the MP4.
- Take a screenshot after each step rather than pressing keys blind. MENU on live TV opens Halo Home.
- To get code onto the box (all of these restart the GUI and interrupt whatever is being watched, so ask first):
  - `python3 tools/boxview.py update --branch <branch>`: the box pulls that branch's latest pushed code from GitHub. Push first.
  - `python3 tools/boxview.py deploy`: installs the local working copy, unpushed changes included.
  - `python3 tools/boxview.py update`: back to the latest release.
- After any of them, check the version in **Plugins → Halo**. A branch build shows as `<VERSION>+git.<commit>`, a deploy as `<VERSION>+dev.<time>`.
- Never press `power`, change channels or flash an image without asking: someone may be watching.
