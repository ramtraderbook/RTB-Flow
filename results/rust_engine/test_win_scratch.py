import ctypes
import os
import pytest

from results.rust_engine import win_scratch
from results.rust_engine.win_scratch import create_child_directory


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
