"""Orbital elements for the tests: two lines in the published format, with their checksums."""


def with_checksum(line: str) -> str:
    """The 68 characters of *line* followed by the digit that closes a published line."""
    assert len(line) == 68
    return line + str(sum(1 if char == '-' else int(char) for char in line if char == '-' or char.isdigit()) % 10)


def station_tle(
    number: int, revolutions: str = '15.50000000', eccentricity: str = '0005000', revision: int = 999
) -> tuple[str, str]:
    """Elements of satellite *number*; *revision* only tells two sets of the same satellite apart."""
    return (
        with_checksum(f'1 {number:5d}U 98067A   26100.00000000  .00010000  00000+0  18000-3 0 {revision:4d}'),
        with_checksum(f'2 {number:5d}  51.6400 120.0000 {eccentricity} 200.0000 160.0000 {revolutions:>11}00000'),
    )
