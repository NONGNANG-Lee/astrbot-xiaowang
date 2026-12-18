# AstrBot Desktop 1.1.0

Version 1.1.0 adds resilient native-window restoration for tray/show-window requests and a lightweight watchdog that repairs a hidden or off-screen frontend without restarting the AstrBot backend.

Version 1.0.1 adds a Ctrl+Shift+R WebView rebuild that preserves the backend process. The optional gift login and ledger shortcuts are shown only when the corresponding local plugin files are installed. No user profile, credentials or local extensions are distributed with the application. The login helper stores authorization outside the transferable profile using Windows user encryption.

The included installed directory is also the build input. To rebuild the host or installer without Docker, copy DesktopSource to an empty working directory. The original release uses x64 Windows, .NET Framework 4.8 csc.exe and PowerShell 7. Use an ordinary user account. All sources are UTF-8.

1. Put a clean copy of the installed program files in build\app. Omit DesktopSource, unins*, user profiles, and log files. Never copy a personal data directory into the staging area. The included AstrBot-4.30.5.zip is the corresponding unmodified upstream source from the v4.30.5 tag. The backend contains 600 unmodified Python files. The packaged, built dashboard in engine\astrbot\dashboard\dist is version v4.30.5. Its Chinese and English first-login hints and Chinese title are adapted by localize.py.
2. Run .\build-shell.ps1 to compile the host and update the entry points. The host uses no system-wide Python or Node installation. MainWindow controls one supervised process, via private stdin and status-only stdout. desktop_engine.py configures the portable runtime and calls the original InitialLoader.
3. To exercise the clean local service and marketplace, run .\build\app\runtime\python.exe -I -B -X utf8 .\test_engine.py. An optional argument can point to an offline, trusted data directory with these custom plugins and the local BGE assets. Testing only copies the plugins and BGE directory, never the main login configuration. Use a clean machine and an unused test port. Set ASTRBOT_DESKTOP_HOME to a fresh throwaway directory and ASTRBOT_DESKTOP_PORT to a high port for a test GUI. Remove both variables before using the normal installed version.
4. For a full installer build, install Inno Setup 7.1.1 x64 to build\tools\inno-bin, and put the signed Microsoft standalone x64 WebView2 installer and Visual C++ 2015-2022 x64 installer at build\tools\WebView2SetupX64.exe and build\tools\VC_redist.x64.exe. Copy AstrBot-4.30.5.zip to build\tools. Run .\package.ps1. Output location is ..\..\outputs relative to this directory. No signing key is included.

## Replacing the runtime from scratch

Use uv 0.13.16 to install the full python-build-standalone Windows CPython 3.12.16 build 20261215 and stage it at build\app\runtime. Create a relocatable uv venv at runtime\env with this Python. Install windows-requirements.txt with uv pip install --link-mode copy using its Scripts\python.exe. Use that environment to run python -m playwright install chromium --only-shell with PLAYWRIGHT_BROWSERS_PATH set to the absolute build\app\browsers path. Expand the WebView2 SDK NuGet archive under build\tools\WebView2 and MinGit under build\app\git. The engine needs the packaged dashboard from the same release. Run stage-runtime.ps1 on this fresh tree to flatten the venv into the full runtime and check dependencies, then build-shell.ps1. The staging script moves only known build outputs and expects an empty staging directory for each new build. Do not run it on a running installation.

## Original input SHA-256

- AstrBot v4.30.5 source archive  0EF7BC4275D34D8D5623D78B28CB6D9E7366F3DA15FCDB7911EB76B53573957C
- Microsoft.Web.WebView2 1.0.4402.50 NuGet  CE932A5FC2E49A050839434EEC3D31F8FF0B7CB8E2FFCC79CB541B256F4B1F2B
- MinGit 2.56.1.2 64-bit  E9A9CAD9BE796C049D2BF709AADB728D85615011675B8E0C67548BDA66F30D28
- Windows uv 0.13.16 wheel  D0215260A0DF8454A670ECD50B3B39296FCF1AFBC798F313914BD131F4F23CFF
- Inno Setup 7.1.1 x64  8A5A6711C3766A6E5FB74F280BA0E3551E719CE94538D901FDBD1F8F9920B3F0
- Microsoft VC redist  CC0FF0EB1DC3F5188AE6300FAEF32BF5BEEBA4BDD6E8E445A9184072096B713B
- Microsoft WebView2 standalone  00E9D4B9A1FC262393234092F4AA5EC565479CAED2801D2DF01634A7429674EB

A new Microsoft Evergreen build will have a different hash. Check the Microsoft Authenticode signature and test the new installer before distributing it. Upstream and component source links are listed in ThirdParty.txt.
