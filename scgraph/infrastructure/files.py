"""What every module needs to fetch and write a file safely: a write under a temporary
name that is then renamed, the download of a file and the record that identifies it,
the session and the check of a download by byte ranges, and the readers of
`SCGRAPH_OFFLINE` and of `offline`.

This module is internal.
"""

import hashlib
import json
import logging
import os
import secrets
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter, Retry

from scgraph.infrastructure.argument_checks import check_is_bool

logger = logging.getLogger(__name__)

# In bytes. A larger download is logged at WARNING, which shows without a logging
# setup.
LARGE_DOWNLOAD_BYTES = 100e6
# In bytes. `download_file` logs the progress of a file of this size or more: a
# small file needs no progress, and the lines of many small files hide the others.
_PROGRESS_BYTES = 50e6
# The failures in a row that one request may have. A build reads the planet for
# hours, so one slow answer of the server must not stop it.
MAX_RETRIES = 10


def is_offline() -> bool:
    """Return True if the environment variable `SCGRAPH_OFFLINE` is `1`: scgraph then
    makes no download unless the caller asks for one. Return False if the variable
    is `0`, empty or not set.

    Raises:
        ValueError: The variable has another value. scgraph does not guess whether
            a value such as `true` means offline.
    """
    value = os.environ.get("SCGRAPH_OFFLINE", "")
    if value not in ("", "0", "1"):
        raise ValueError(f"SCGRAPH_OFFLINE must be 1 or 0, not '{value}'")
    return value == "1"


def resolve_offline(offline: bool | None) -> bool:
    """Return whether a call may download nothing: `offline`, or the value of the
    environment variable `SCGRAPH_OFFLINE` when `offline` is None.

    Raises:
        TypeError: `offline` is neither a bool nor None.
        ValueError: `offline` is None and the variable has a value that
            `is_offline` refuses.
    """
    if offline is None:
        return is_offline()
    check_is_bool(offline, "offline")
    return offline


@contextmanager
def write_atomically(
    filename: str | os.PathLike,
    suffix: str,
    folder: str | os.PathLike | None = None,
) -> Iterator[Path]:
    """Give the path of a temporary file, and move it onto `filename` when the block
    ends without an error.

    A program that writes directly to `filename` empties the previous file first. If
    the disk is full a moment later, the user has lost the previous file, and the new
    one is not complete. Here, `filename` changes only at the end, in one move:

        with write_atomically("lines.json", "saving") as temporary:
            # `temporary` is a path such as .lines.json.4021.9f3a01bc.saving
            temporary.write_text("[]")
        # Now lines.json holds the new content

    When the block fails, the function removes the temporary file, and `filename` stays
    as it was. The block creates the temporary file itself. The new file gets the
    permissions of the previous one.

    Args:
        filename: The path of the file to write. Its folder is created if it is
            missing when the block ends. `filename` can also be a pipe or a device,
            such as `/dev/stdout`. It then receives a copy of the temporary file.
        suffix: The end of the name of the temporary file, such as `saving`.
        folder: The folder of the temporary file. The default is the folder of
            `filename`.

    Yields:
        The path of the temporary file.

    Raises:
        PermissionError: `filename` is protected against writing. Or, on Windows, a
            process has mapped `filename`, so the move cannot replace it.
    """
    # When `filename` is a symbolic link, the target is the file that the link names.
    # Otherwise, the move would put the new file in place of the link.
    target = Path(os.path.realpath(filename))
    # A pipe or a device passes the bytes to a reader and keeps none. So it has no
    # previous content to protect, and a move would put a file in its place. The function
    # copies the temporary file into it instead.
    is_pipe_or_device = os.path.exists(filename) and not (
        os.path.isfile(filename) or os.path.isdir(filename)
    )
    if is_pipe_or_device:
        # A user may not create a file beside a device, in /dev
        folder = tempfile.gettempdir()
    elif target.exists():
        # The user can protect a file against writing, for example with `chmod 444`. The
        # move below would replace this file without an error. So the function first opens
        # the file in append mode and writes nothing. This changes no byte, and raises a
        # PermissionError when the file is protected.
        open(target, "ab").close()
    folder = target.parent if folder is None else Path(folder)
    temporary = folder.joinpath(
        f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.{suffix}"
    )
    try:
        yield temporary
        if is_pipe_or_device:
            with (
                open(temporary, "rb") as temporary_file,
                open(filename, "wb") as pipe_or_device,
            ):
                shutil.copyfileobj(temporary_file, pipe_or_device)
            temporary.unlink()
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.copymode(target, temporary)
        os.replace(temporary, target)
    except BaseException as error:
        temporary.unlink(missing_ok=True)
        if isinstance(error, OSError) and error.filename == str(temporary):
            # The user does not know the temporary file. Name the file of the user
            error.filename = os.fspath(filename)
        raise


def write_json(filename: str | os.PathLike, value: object) -> None:
    """Write a value to a JSON file. A write that fails leaves the previous file as it
    was, because the function writes with `write_atomically`.

    Args:
        filename: The path of the file to write.
        value: A value that `json.dump` accepts.
    """
    with write_atomically(filename, "saving") as temporary:
        with open(temporary, "x", encoding="utf-8") as file:
            json.dump(value, file)


def create_retry_session() -> requests.Session:
    """Return a session that sends the User-Agent `scgraph`, and that tries a request
    again up to `MAX_RETRIES` times when the server answers 429 or 5xx.

    Returns:
        A `requests.Session` with these two settings, for HTTP and HTTPS.
    """
    session = requests.Session()
    session.headers["User-Agent"] = "scgraph"
    adapter = HTTPAdapter(
        max_retries=Retry(
            total=MAX_RETRIES,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
        )
    )
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def should_retry_request(error: Exception) -> bool:
    """Return True when a new request may succeed after `error`.

    A network error, and an answer 429 (Too Many Requests) or 5xx, may pass on a
    new try. A new request gets the same answer 4xx from the server. A
    `requests.exceptions.RetryError` means that the session of `create_retry_session`
    already tried `MAX_RETRIES` times, so a new try is useless.

    Args:
        error: The exception of a request: a `requests.RequestException`, an
            `OSError` or a `TimeoutError`.
    """
    if isinstance(error, requests.exceptions.RetryError):
        return False
    status_code = getattr(getattr(error, "response", None), "status_code", None)
    return status_code is None or status_code == 429 or status_code >= 500


def check_byte_range_answer(
    response: requests.Response, tag: str, size: int
) -> None:
    """Refuse an answer that is not a byte range of the expected version of a file.

    Args:
        response: The answer to a request with a `Range` header.
        tag: The ETag, or the Last-Modified date, that the file had at the start.
        size: The size of the file at the start, in bytes.

    Raises:
        ValueError: The server ignored the byte range, or the file has another tag
            or another size. The server then replaced the file during the download.
    """
    headers = response.headers
    answer_tag = headers.get("ETag") or headers.get("Last-Modified")
    total = headers.get("Content-Range", "").rpartition("/")[2]
    if response.status_code != 206 or answer_tag != tag or total != str(size):
        raise ValueError(f"{response.url} changed or ignores byte ranges")


def download_file(
    url: str,
    filename: str | os.PathLike,
    session: requests.Session | None = None,
) -> None:
    """Download `url` to `filename`. The function first logs the size of the file: at
    WARNING above `LARGE_DOWNLOAD_BYTES`, at INFO below. For a file of 50 MB or more,
    when the server gives the size, it then logs at INFO the megabytes done at each
    tenth of the download.

    The function writes to a temporary file in the folder of `filename`, and renames it
    to `filename` when the download is complete. A download that stops leaves
    `filename` as it was, and removes the temporary file. A process that is killed
    during the download leaves the temporary file: its name starts with a dot and ends
    with `.download`. `session`, such as `create_retry_session()`, sends the request
    in place of `requests.get`.

    Raises:
        requests.HTTPError: The server refuses the request.
        requests.RequestException: The download stops before its end.
    """
    with (session or requests).get(url, stream=True, timeout=60) as response:
        response.raise_for_status()
        size = int(response.headers.get("Content-Length", 0))
        logger.log(
            logging.WARNING if size > LARGE_DOWNLOAD_BYTES else logging.INFO,
            "Downloading %s (%.1f MB)",
            url,
            size / 1e6,
        )
        next_tenth = 1
        with (
            write_atomically(filename, "download") as download,
            open(download, "wb") as file,
        ):
            for chunk in response.iter_content(chunk_size=1 << 20):
                file.write(chunk)
                # The raw stream counts the bytes received, as Content-Length does,
                # also when requests decompresses them.
                done = response.raw.tell()
                if size >= _PROGRESS_BYTES and done >= next_tenth * size / 10:
                    logger.info(
                        "Downloaded %.1f of %.1f MB", done / 1e6, size / 1e6
                    )
                    next_tenth = done * 10 // size + 1
            # Some versions of urllib3 end a short answer without an error
            received = response.raw.tell()
            if size and received < size:
                raise requests.ConnectionError(
                    f"The download of {url} stopped at {received} of {size} bytes"
                )


def identify_file(filename: str | os.PathLike) -> dict[str, str | int]:
    """Return the record that identifies a downloaded file: its `sha256`, as
    hexadecimal digits, and its size in `bytes`."""
    with open(filename, "rb") as file:
        return {
            "sha256": hashlib.file_digest(file, "sha256").hexdigest(),
            "bytes": os.path.getsize(filename),
        }


def download_published_file(url: str, filename: str | os.PathLike) -> None:
    """Download a file that scgraph publishes, as `download_file` does, and turn a
    refusal of the server into a plain error.

    Raises:
        FileNotFoundError: The server answers 404: it has no file at `url`.
        ConnectionError: The server answers another error status.
        requests.RequestException: The download stops before its end.
    """
    try:
        download_file(url, filename)
    except requests.HTTPError as error:
        status_code = error.response.status_code
        if status_code == 404:
            raise FileNotFoundError(
                f"The server has no file at {url}"
            ) from error
        raise ConnectionError(
            f"Failed to download '{url}'. HTTP status: {status_code}."
        ) from error
