OnVOX CAST  v1.0.0
Live streaming & recording studio for reaction videos
Made by OnVOX Technologies
=====================================================

A) MAKE THE INSTALLER  (OnVOX_Cast_Setup_1.0.0.exe)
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
       Output\OnVOX_Cast_Setup_1.0.0.exe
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
