# 01_install.md — Nautilus Trader Installation (Validated)

## Environment

- OS: Windows 11 Home 10.0.26200
- Python: 3.14.3 (C:\Python314\python.exe)
- Shell: PowerShell / Bash (Git Bash)
- nautilus_trader: 1.227.0

## Steps

### 1. Verify Python

```powershell
python --version
# Expected: Python 3.14.3
```

### 2. Create isolated venv

```powershell
python -m venv C:\Users\ramir\Desktop\RTB-Flow-nautilus\.venv-nautilus
```

### 3. Install nautilus_trader

```powershell
& 'C:\Users\ramir\Desktop\RTB-Flow-nautilus\.venv-nautilus\Scripts\pip.exe' install nautilus_trader
```

**Result:** Downloads `nautilus_trader-1.227.0-cp314-cp314-win_amd64.whl` (104.2 MB)
- Binary wheel available for Python 3.14 on Windows x64 — NO Rust compilation needed
- Download + install time: ~60s on a decent connection
- All dependencies resolved automatically (numpy, pandas, pyarrow, msgspec, etc.)

### 4. Verify

```powershell
& 'C:\Users\ramir\Desktop\RTB-Flow-nautilus\.venv-nautilus\Scripts\python.exe' -c "import nautilus_trader; print(nautilus_trader.__version__)"
# Expected: 1.227.0
```

## Key dependencies installed

| Package          | Version   | Notes                         |
|------------------|-----------|-------------------------------|
| nautilus_trader  | 1.227.0   | Core — binary wheel cp314     |
| numpy            | 2.4.6     |                               |
| pandas           | 2.3.3     |                               |
| pyarrow          | 24.0.0    |                               |
| msgspec          | 0.21.1    | Fast serialization            |

## Notes

- Python 3.14 is supported (binary wheel exists on PyPI as of 2026-05-19)
- No Rust toolchain required
- No conda/WSL needed — native Windows pip install works
