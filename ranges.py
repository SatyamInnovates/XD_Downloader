from typing import NamedTuple


class ByteRange(NamedTuple):
    start: int
    end: int

    @property
    def size(self) -> int:
        return self.end - self.start + 1

    @property
    def http_header(self) -> str:
        return f"bytes={self.start}-{self.end}"


def split_ranges(total_size: int, max_chunks: int,min_chunk_size: int = 1024 * 1024) -> list[ByteRange]:

    if total_size <= 0:
        raise ValueError(f"total_size must be positive, got {total_size}")
    if max_chunks <= 0:
        raise ValueError(f"max_chunks must be positive, got {max_chunks}")
    if min_chunk_size <= 0:
        raise ValueError(f"min_chunk_size must be positive, got {min_chunk_size}")

    sensible_chunks = max(1, total_size // min_chunk_size)
    num_chunks = min(max_chunks, sensible_chunks, total_size)

    part_size = total_size // num_chunks
    ranges: list[ByteRange] = []

    for i in range(num_chunks):
        start = i * part_size
        end = (total_size - 1) if i == num_chunks - 1 else (start + part_size - 1)
        ranges.append(ByteRange(start, end))

    return ranges


