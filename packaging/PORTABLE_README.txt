ROKOVOX — Windows portable

Run ROKOVOX.exe from the new application folder. Keep _internal and tools.
CLEAN starts with no game profiles. Create a game or import a game-profile ZIP.
Test Mode is ON. Choose a capture device, audio output and subtitle region for
your game. No voices or API credentials are assigned on a fresh install.
No paid TTS is performed by packaging or setup.

PERSONAL: explicitly selected user data is preserved byte-for-byte. Existing
settings, including Test Mode, are not silently changed. Credentials are copied
only with the explicit IncludeSecrets option. Never publish a PERSONAL folder.
On the same Windows account the Light/Dark choice remains in the existing
ROKOVOX/Appearance QSettings store. No registry import/export is performed.

Logs created during use are in logs/runs. Exact cache is in data/tts-cache.
Do not merge folders or replace files inside an older installation. Keep the
previous portable intact for rollback; close the running application first.
Uncertain-payment state currently survives Start/Stop only inside one process.
SAFE-03 crash-persistent protection is not implemented.
