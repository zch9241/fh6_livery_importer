from __future__ import annotations

import json
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog


def main() -> None:
    kind, initial = sys.argv[1:]
    path = Path(initial) if initial else Path.home()
    folder = path if path.is_dir() else path.parent
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        options = {"parent": root, "initialdir": str(folder)}
        if kind == "directory":
            selected = filedialog.askdirectory(**options, title="选择目录", mustexist=True)
        elif kind == "livery":
            selected = filedialog.askopenfilename(
                **options, title="选择涂装文件", filetypes=[("涂装正文", "*C_livery"), ("所有文件", "*")],
            )
        else:
            label, pattern = ("批次清单", "manifest.json") if kind == "manifest" else ("车型 JSON", "*.json")
            selected = filedialog.askopenfilename(
                **options, title=f"选择{label}", filetypes=[(label, pattern)],
                initialfile=path.name if path.is_file() else "",
            )
        print(json.dumps(selected or None))
    finally:
        root.destroy()


if __name__ == "__main__":
    main()
