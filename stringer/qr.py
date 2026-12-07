from ctypes import CDLL, POINTER, Structure, c_char_p, c_int, c_ubyte
from ctypes.util import find_library


class QRCode(Structure):
    _fields_ = [("version", c_int), ("width", c_int), ("data", POINTER(c_ubyte))]


def qr_svg(value: str) -> str:
    library = CDLL(find_library("qrencode") or "libqrencode.so.4")
    library.QRcode_encodeData.argtypes = [c_int, c_char_p, c_int, c_int]
    library.QRcode_encodeData.restype = POINTER(QRCode)
    library.QRcode_free.argtypes = [POINTER(QRCode)]
    library.QRcode_free.restype = None
    data = value.encode("utf-8")
    code = library.QRcode_encodeData(len(data), data, 0, 1)
    if not code:
        raise RuntimeError("Could not encode the owner URL as a QR code.")
    try:
        width = code.contents.width
        modules = code.contents.data[:width * width]
    finally:
        library.QRcode_free(code)
    size = width + 8
    squares = "".join(
        f"M{x + 4} {y + 4}h1v1h-1z"
        for y in range(width)
        for x in range(width)
        if modules[y * width + x] & 1
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'shape-rendering="crispEdges"><rect width="{size}" height="{size}" fill="#fff"/>'
        f'<path d="{squares}" fill="#000"/></svg>'
    )
