import ctypes
import os
import pytest

from results.rust_engine import win_scratch
from results.rust_engine.win_scratch import create_child_directory, create_child_file, open_scratch_root


@pytest.fixture
def parent_handle(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows handle API")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                   ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                   ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int
    handle = kernel.CreateFileW(str(tmp_path), 0x00100081, 3, None, 3, 0x02000000, None)
    assert handle != ctypes.c_void_p(-1).value
    try:
        yield tmp_path, handle
    finally:
        assert kernel.CloseHandle(handle)


def test_create_and_release(parent_handle):
    parent, handle = parent_handle
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetHandleInformation.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.GetHandleInformation.restype = ctypes.c_int
    with create_child_directory(handle, "new-child") as child:
        assert (parent / "new-child").is_dir()
        flags = ctypes.c_uint32()
        assert kernel.GetHandleInformation(child, ctypes.byref(flags))
    assert not kernel.GetHandleInformation(child, ctypes.byref(flags))


def test_file_create_readback_and_collision(parent_handle):
    parent, handle = parent_handle
    with create_child_file(handle, 'new.bin') as stream:
        stream.write(b'abc\x00')
        stream.flush()
        stream.seek(0)
        assert stream.read() == b'abc\x00'
    assert (parent / 'new.bin').read_bytes() == b'abc\x00'
    with pytest.raises(FileExistsError):
        with create_child_file(handle, 'new.bin'):
            pytest.fail('collision accepted')
    assert (parent / 'new.bin').read_bytes() == b'abc\x00'


def test_release_on_exception(parent_handle):
    _, handle = parent_handle
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetHandleInformation.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.GetHandleInformation.restype = ctypes.c_int
    with pytest.raises(RuntimeError):
        with create_child_directory(handle, "exception-child") as child:
            raise RuntimeError("test")
    assert not kernel.GetHandleInformation(child, ctypes.byref(ctypes.c_uint32()))


def test_unsupported_os(monkeypatch):
    monkeypatch.setattr(win_scratch.os, "name", "unsupported")
    with pytest.raises(OSError, match="Windows directory handles"):
        with create_child_directory(1, "child"):
            pytest.fail("unsupported OS accepted")


def test_open_existing_root_and_hold_chain(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows handle API")
    root = tmp_path / "ordinary"
    root.mkdir()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetHandleInformation.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.GetHandleInformation.restype = ctypes.c_int
    with open_scratch_root(str(root)) as handle:
        assert kernel.GetHandleInformation(handle, ctypes.byref(ctypes.c_uint32()))
        with create_child_directory(handle, "child"):
            assert (root / "child").is_dir()
    assert not kernel.GetHandleInformation(handle, ctypes.byref(ctypes.c_uint32()))


def test_open_missing_and_file(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows handle API")
    file = tmp_path / "file"
    file.write_text("fixture")
    for path in (tmp_path / "missing", file):
        with pytest.raises(OSError):
            with open_scratch_root(str(path)):
                pytest.fail("non-directory accepted")


def test_chain_handles_closed_on_missing_and_rejected_attributes(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows handle API")
    root = tmp_path / "ordinary"
    root.mkdir()
    load = ctypes.WinDLL
    closed = []
    reject = [False]

    class KernelProxy:
        def __init__(self):
            self.dll = load("kernel32", use_last_error=True)
            def close(handle):
                closed.append(handle)
                return self.dll.CloseHandle(handle)
            def attributes(handle, info_class, buffer, size):
                ok = self.dll.GetFileInformationByHandleEx(handle, info_class, buffer, size)
                if ok and reject[0]:
                    ctypes.cast(buffer, ctypes.POINTER(ctypes.c_uint32))[0] |= 0x400
                return ok
            self.CloseHandle = close
            self.GetFileInformationByHandleEx = attributes

        def __getattr__(self, name):
            return getattr(self.dll, name)

    monkeypatch.setattr(win_scratch.ctypes, "WinDLL", lambda name, **kwargs:
                        KernelProxy() if name == "kernel32" else load(name, **kwargs))
    with pytest.raises(OSError):
        with open_scratch_root(str(root / "missing")):
            pytest.fail("missing path accepted")
    assert len(closed) >= 2
    kernel = load("kernel32", use_last_error=True)
    kernel.GetHandleInformation.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.GetHandleInformation.restype = ctypes.c_int
    assert all(not kernel.GetHandleInformation(h, ctypes.byref(ctypes.c_uint32())) for h in closed)
    closed.clear()
    reject[0] = True
    with pytest.raises(OSError, match="nonordinary"):
        with open_scratch_root(str(root)):
            pytest.fail("reparse attribute accepted")
    assert len(closed) == 1
    assert not kernel.GetHandleInformation(closed[0], ctypes.byref(ctypes.c_uint32()))


@pytest.mark.parametrize("path", ["relative", "C:relative", "\\\\server\\share", "\\\\?\\C:\\foo", "C:\\foo\\..\\bar", "C:/foo", "C:\\foo\\"])
def test_reject_unsupported_paths(path):
    with pytest.raises(ValueError):
        with open_scratch_root(path):
            pytest.fail("unsupported path accepted")


def test_root_unsupported_os(monkeypatch):
    monkeypatch.setattr(win_scratch.os, "name", "unsupported")
    with pytest.raises(OSError, match="Windows"):
        with open_scratch_root("C:\\ordinary"):
            pytest.fail("unsupported OS accepted")


def test_collision(parent_handle):
    parent, handle = parent_handle
    (parent / "existing").mkdir()
    with pytest.raises(OSError):
        with create_child_directory(handle, "existing"):
            pytest.fail("collision accepted")
    assert (parent / "existing").is_dir()


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "a:b", "a\x00b"])
def test_invalid_component(parent_handle, name):
    parent, handle = parent_handle
    with pytest.raises(ValueError):
        with create_child_directory(handle, name):
            pytest.fail("invalid name accepted")
    assert list(parent.iterdir()) == []
