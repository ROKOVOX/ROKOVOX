"""Use the standard PortAudio wheel DLL in the Windows x64 CLEAN bundle."""

import os


os.environ.pop('SD_ENABLE_ASIO', None)
