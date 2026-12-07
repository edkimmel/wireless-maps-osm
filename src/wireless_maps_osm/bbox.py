from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BBox:
    """[west, south, east, north] in WGS84 degrees."""

    west: float
    south: float
    east: float
    north: float

    @classmethod
    def parse(cls, text: str) -> "BBox":
        parts = [float(p) for p in text.split(",")]
        if len(parts) != 4:
            raise ValueError("bbox must be west,south,east,north")
        box = cls(*parts)
        if not (box.west < box.east and box.south < box.north):
            raise ValueError("bbox must satisfy west < east and south < north")
        if not (-180 <= box.west <= 180 and -180 <= box.east <= 180 and -90 <= box.south <= 90 and -90 <= box.north <= 90):
            raise ValueError("bbox is outside WGS84 bounds")
        return box

    def contains(self, lng: float, lat: float) -> bool:
        return self.west <= lng <= self.east and self.south <= lat <= self.north

    def intersects(self, west: float, south: float, east: float, north: float) -> bool:
        return not (east < self.west or west > self.east or north < self.south or south > self.north)

    def as_list(self) -> list[float]:
        return [self.west, self.south, self.east, self.north]

    def __str__(self) -> str:
        return ",".join(repr(v) for v in self.as_list())
