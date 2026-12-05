"""PyInstaller entry point of sumire-update.exe (built without Qt, Pillow or cryptography)."""
from sumire.update_tool import main

if __name__ == "__main__":
    raise SystemExit(main())
