"""The little of WebSocket (RFC 6455) that a server needs for one client."""
from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable, Iterator

from .line import MOST_MESSAGE, PIECE

#: The kinds of a frame.
_MORE, TEXT, _BINARY, CLOSE, PING, _PONG = 0, 1, 2, 8, 9, 10
#: Why a connection closes, by number: as wanted, the server goes, or the
#: client said something that is wrong, of another kind, or too long.
FINE, GOES, _WRONG, _KIND, _LONG = 1000, 1001, 1002, 1003, 1009


class Broken(Exception):
    """The client does not keep to the rules: the number that says why."""

    def __init__(self, code: int, why: str) -> None:
        super().__init__(why)
        self.code = code


def accept(key: str) -> str:
    """The word that shows the client that this server means it."""
    return base64.b64encode(hashlib.sha1(  # noqa: S324  the RFC wants this one
        f"{key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11".encode("latin-1")
    ).digest()).decode("ascii")


def _frame(kind: int, data: bytes, last: bool = True) -> bytes:
    size = len(data)
    length = bytes([size]) if size < 126 else (
        b"\x7e" + size.to_bytes(2) if size < 1 << 16 else
        b"\x7f" + size.to_bytes(8))
    return bytes([kind | (0x80 if last else 0)]) + length + data


def text(piece: bytes, first: bool, last: bool) -> bytes:
    """The frame for a piece of a message."""
    return _frame(TEXT if first else _MORE, piece, last)


def pong(data: bytes) -> bytes:
    """The answer to a ping that said *data*."""
    return _frame(_PONG, data)


def close(code: int, why: str) -> bytes:
    """The last frame. It has room for 123 bytes of *why*."""
    said = why.encode("utf-8")[:123].decode("utf-8", "ignore")
    return _frame(CLOSE, code.to_bytes(2) + said.encode("utf-8"))


def _open(data: bytes, mask: bytes) -> bytes:
    """*data* without the *mask* that a client has to put over it."""
    size = len(data)
    over = (mask * (size // 4 + 1))[:size]
    return (int.from_bytes(data) ^ int.from_bytes(over)).to_bytes(size)


def heard(read: Callable[[int], bytes]) -> Iterator[tuple[int, bytes, bool]]:
    """What the client says, from *read*, which gives just so many bytes: the
    kind (`TEXT`, `PING`, `CLOSE`), the data, and whether the message ends
    there. A long message comes in pieces, whatever frames the client made."""
    going_on, total = False, 0
    while True:
        first, second = read(2)
        last, kind, size = bool(first & 0x80), first & 0x0F, second & 0x7F
        if first & 0x70 or not second & 0x80:
            raise Broken(_WRONG, "a frame that is not as the protocol says")
        if kind >= CLOSE:
            if kind > _PONG or not last or size > 125:
                raise Broken(_WRONG, "a frame that is not as the protocol "
                                     "says")
        elif kind == _BINARY:
            raise Broken(_KIND, "text only")
        elif kind not in (_MORE, TEXT) or (kind == _MORE) is not going_on:
            raise Broken(_WRONG, "a message inside another")
        if size > 125:
            size = int.from_bytes(read(2 if size == 126 else 8))
        mask = read(4)
        if kind >= CLOSE:
            data = _open(read(size), mask)
            if kind != _PONG:
                yield kind, data, True
            continue
        total += size
        if total > MOST_MESSAGE:
            raise Broken(_LONG, "a message that is too long")
        while True:
            data = _open(read(min(size, PIECE)), mask)
            size -= len(data)
            yield TEXT, data, last and not size
            if not size:
                break
        going_on = not last
        if last:
            total = 0
