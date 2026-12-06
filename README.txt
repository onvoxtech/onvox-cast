OnVOX CAST  v1.4.0
Live streaming & recording studio for reaction videos
Made by OnVOX Technologies
=====================================================

A) MAKE THE INSTALLER  (OnVOX_Cast_Setup_1.4.0.exe)
---------------------------------------------------
You do this once on your PC. Then you can give the Setup.exe to anyone -
they don't need Python.

1. Install Python 3.12 or newer from python.org/downloads
   -> on the first screen tick "Add python.exe to PATH".
2. Install Inno Setup 6 (free) from https://jrsoftware.org/isdl.php
   (this is the tool that makes the Setup.exe).
3. Unzip this folder, e.g. to Documents\OnVOXCast
4. Double-click build.bat and wait (5-10 minutes the first time).
5. When it says DONE, the installer is in the "Output" folder:
       Output\OnVOX_Cast_Setup_1.4.0.exe
   Double-click it to install OnVOX Cast like any normal program
   (Start menu + desktop shortcut + uninstaller).

If Windows SmartScreen says "Windows protected your PC", click
"More info" -> "Run anyway". (This happens with every new program that
isn't code-signed yet.)

B) RUN WITHOUT INSTALLING (for testing)
---------------------------------------
Double-click install.bat once, then run.bat.

C) USING ONVOX CAST
-------------------
1. Audio / Ducking tab: pick your microphone and your HEADPHONES.
   Set "Voice sensitivity" so the red line sits just above the bar when
   you're quiet.
2. Webcam tab: pick the right camera number.
3. Source / Clips tab - what you react to:
   - Video file (built-in player), or
   - A window (Chrome, VLC, a game...), or
   - Whole screen.
   Keep "Include PC sound" ticked for window/screen sources.
4. Layout tab / preview: click a layer, drag to move, mouse wheel to
   resize, "Blur edges" to blend it in.
   Drag the divider between the preview and the settings panel to make
   the preview bigger or smaller (your position is remembered).
5. Stream / Record settings tab: paste your YouTube stream key
   (YouTube Studio -> Create -> Go live -> Stream) and pick a save folder.
6. Buttons under the preview:
   RECORDING:   ● Record   ⏸ Pause / ▶ Resume   ■ Stop
   LIVE STREAM: 📡 Go Live   ■ End stream
   When you stop recording, a Save As window lets you name the MP4.

NEW IN 1.4.0  (Layout and Webcam tabs)
- Screen shape: 16:9 Landscape (YouTube) or 9:16 Portrait (Reels/Shorts).
  Preview, stream and recording all follow it (1280x720 or 720x1280).
- Quick layouts: Clip full + webcam at Top L / Top R / Bottom L / Bottom R /
  Center, Webcam full + clip at the same 5 spots, Clip top / webcam bottom,
  Webcam top / clip bottom, Side by side, Logo corners, Default layout.
- Reset buttons: Reset size & position, Reset crop, Reset everything.
- Webcam tab: 'Detect cameras' finds your webcams by name - pick from the list.

NEW IN 1.3.0  (Audio tab -> Room noise & voice detection)
- Smart voice detection: ducks only when you are clearly louder than your
  room (ignores fan/AC, typing, knocks, coughs). Grey line on the meter =
  room noise, red line = where ducking starts.
- Noise reduction: cleans fan, AC, hum and hiss from your mic (also in the
  recording). Strength slider.
- Learn room noise: press it and stay quiet for 3 seconds.
- Noise gate (optional): silences the mic between your words.
- Ducks without you talking? Raise 'Voice must be louder than room by'.
  Misses your voice? Lower it (6 dB in a loud AC/fan room).

NEW IN 1.2.0
- Logo: Layout tab -> "Add / change logo" (PNG/JPG). Move, resize, crop,
  opacity, soft edges, blend modes and "Remove background" (makes the
  logo's background colour see-through). The logo always stays on top.
- Crop and blend modes (Normal, Screen, Multiply, Add, Lighten, Darken)
  work on the clip and webcam too - e.g. crop black bars off a clip.

NEW IN 1.1.0
- Audio tab: every mic, USB mixer and audio interface is listed. Pick your
  mixer, then "Mixer channels" (e.g. Channel 1 only = the mic in input 1).
- Effects tab: Old Radio, Telephone, Echo, Reverb, Robot, Underwater - on
  the clip sound and/or your voice, with Amount and other controls.
- Recording also saves  <name>_clip.wav  and  <name>_voice.wav  next to the
  video (can be turned off in Stream / Rec).
- Stream / Rec tab -> "Remix a recording": change clip and voice volume of a
  finished recording and save a new MP4.

TIPS
- Always use headphones.
- Don't capture the screen OnVOX Cast is on (mirror effect) - capture a
  window or your second monitor.
- Settings are saved in %APPDATA%\OnVOX Cast\settings.json (contains
  your stream key - don't share it).
- Recordings go to Videos\OnVOX Cast unless you choose another folder.

FILES
  app.py, engine.py, capture.py, theme.py   - the program
  assets\                                   - logos and icon
  build.bat, onvox_cast.spec, version_info.txt, installer\  - build files

(c) 2026 OnVOX Technologies. All rights reserved.
