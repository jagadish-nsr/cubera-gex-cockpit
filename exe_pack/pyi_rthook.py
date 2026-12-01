# PyInstaller runtime hook. Runs before the entry script, so path redirects
# exist before any module resolves its repository from __file__.
from exe_pack.frozen_paths import prepare_frozen

prepare_frozen()
