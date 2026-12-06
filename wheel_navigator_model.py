from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from livery_metadata import parse_header, read_car_names, read_header
from livery_paths import SaveLocation, check_path
from livery_positions import SAVE_LIVERY, layout_snapshot, read_game_layout


WHEEL_DELTA = 120


@dataclass(frozen=True)
class Livery:
    key: str
    row: int
    column: int
    car_id: int
    car_name: str = ""
    title: str = ""
    author: str = ""
    thumbnail: Path | None = None
    metadata_error: str = ""
    game_date: str = ""

    @property
    def display_name(self) -> str:
        return self.title or self.key

    @property
    def position_label(self) -> str:
        return f"第 {self.column} 列{'上排' if self.row == 1 else '下排'}"

    def matches(self, query: str, field: str) -> bool:
        id_match = query.isascii() and query.isdigit() and (query.lstrip("0") or "0") == str(self.car_id)
        values = {"车型": self.car_name, "涂装名": self.title, "作者": self.author, "存档条目": self.key}
        if field == "车辆 ID":
            return id_match
        if field == "全部字段":
            return id_match or any(query in value.casefold() for name, value in values.items() if name != "存档条目")
        return query in values[field].casefold()


@dataclass
class Catalogue:
    root: Path
    columns: int
    entries: dict[str, Livery]
    positions: dict[tuple[int, int], Livery]
    warning: str
    revision: str

    @classmethod
    def load(cls, location: SaveLocation, cars_json: Path | None, cars_cdn_url: str | None = None) -> Catalogue:
        root, revision = layout_snapshot(location)
        columns, positions = read_game_layout(root)
        try:
            cars = read_car_names(cars_json, cars_cdn_url)
            warning = "" if cars else "车型表不可用，可按车辆 ID、涂装名或作者搜索。"
        except (OSError, ValueError) as error:
            cars, warning = {}, f"无法读取车型表：{error}"
        entries = {}
        for key, (row, column) in positions.items():
            car_id = int(SAVE_LIVERY.fullmatch(key).group(1))
            title = author = error = game_date = ""
            thumbnail = None
            folder = root / key
            try:
                if folder.is_dir():
                    check_path(folder, directory=True)
                    header_path = folder / "header"
                    thumbnail = folder / "bigThumb.webp"
                else:
                    header_path = root / f"{key}.header"
                    thumbnail = root / f"{key}.bigThumb.webp"
                header = parse_header(read_header(header_path))
                title, author, error = header.name, header.author or "", header.error
                if header.game_date:
                    game_date = header.game_date.isoformat()
            except (OSError, ValueError) as failure:
                error = str(failure)
            entries[key] = Livery(key, row, column, car_id, cars.get(car_id, ""), title, author, thumbnail, error, game_date)
        if layout_snapshot(location) != (root, revision):
            raise ValueError("读取期间存档版本或内容已切换，请刷新。")
        return cls(root, columns, entries, {(entry.row, entry.column): entry for entry in entries.values()},
                   warning, revision)

    def search(self, query: str, field: str, query2: str = "", field2: str = "全部字段") -> list[Livery]:
        conditions = [(value.strip().casefold(), name) for value, name in ((query, field), (query2, field2))
                      if value.strip()]
        return [entry for entry in self.entries.values() if all(entry.matches(*condition) for condition in conditions)]

    def neighbours(self, column: int) -> range:
        return range(max(1, column - 2), min(self.columns, column + 2) + 1)


def sign(value: int | Fraction) -> int:
    return (value > 0) - (value < 0)


def rounded(value: Fraction) -> int:
    return int(value + Fraction(1, 2)) if value >= 0 else -rounded(-value)


@dataclass(frozen=True)
class Measurement:
    kind: str
    start_key: str
    start_column: int
    end_key: str
    end_column: int
    delta: int
    legacy: bool = False

    @classmethod
    def from_record(cls, record: dict) -> Measurement:
        fields = {"legacy": True, **record}
        if fields["kind"] == "fast":
            fields.update(kind="wheel", legacy=True)
        elif fields["kind"] == "slow":
            fields["kind"] = "wheel"
        return cls(**fields)

    @property
    def direction(self) -> int:
        return sign(self.end_column - self.start_column)

    @property
    def wheel_direction(self) -> int:
        return sign(self.delta)

    @property
    def columns_per_notch(self) -> Fraction:
        return Fraction(abs(self.end_column - self.start_column) * WHEEL_DELTA, abs(self.delta))


class Calibration:
    def __init__(self, samples: list[Measurement] | None = None):
        self.samples: list[Measurement] = []
        self._pair: list[Measurement] = []
        for sample in samples or []:
            self.add(sample)

    @property
    def down_direction(self) -> int:
        return self.samples[0].direction if self.samples else 0

    @property
    def measurement_count(self) -> int:
        return len(self._pair)

    @property
    def ratio(self) -> Fraction | None:
        return self._pair[0].columns_per_notch if self.ready else None

    @property
    def ready(self) -> bool:
        return self.measurement_count == 2

    @property
    def needs_retry(self) -> bool:
        if not self.samples or self._pair:
            return False
        last = self.samples[-1]
        return last.kind == "wheel" and not last.legacy

    def add(self, sample: Measurement) -> None:
        if (sample.kind not in ("direction", "wheel")
                or any(type(value) is not int for value in (sample.start_column, sample.end_column, sample.delta))
                or type(sample.legacy) is not bool
                or not sample.direction or not sample.delta or min(sample.start_column, sample.end_column) <= 1
                or not all(isinstance(key, str) and key for key in (sample.start_key, sample.end_key))):
            raise ValueError("样本需要在列表中段单向滚动，并确认不同的起止列。")
        if sample.kind == "direction":
            if self.samples or sample.delta >= 0:
                raise ValueError("定向时请只向下滚动。")
        elif not self.down_direction or sample.direction != self.column_direction(sample.wheel_direction):
            raise ValueError("样本的滚轮方向和实际列号与定向结果不符。")
        elif not sample.legacy:
            if self.ready:
                raise ValueError("滚轮校准已完成。如需重测，请先重置校准。")
            if self._pair and sample.columns_per_notch != self._pair[0].columns_per_notch:
                self._pair.clear()
            else:
                self._pair.append(sample)
        self.samples.append(sample)

    def column_direction(self, wheel_direction: int) -> int:
        return -wheel_direction * self.down_direction


def use_end_route(target: int, columns: int) -> bool:
    return columns - target < target - 1


@dataclass
class WheelCounter:
    ticks: int = 0
    remainder: int = 0

    def add(self, delta: int) -> int:
        combined = self.remainder + delta
        ticks = sign(combined) * (abs(combined) // WHEEL_DELTA)
        self.remainder = combined - ticks * WHEEL_DELTA
        self.ticks += ticks
        return ticks


@dataclass
class FocusSession:
    state: str = "armed"

    def focus_changed(self, in_game: bool) -> None:
        if self.state == "armed" and in_game:
            self.state = "active"
        elif self.state == "active" and not in_game:
            self.state = "paused"

    def pause(self) -> None:
        self.state = "paused"


class Navigation(FocusSession):
    def __init__(self, start: Livery, columns: int, calibration: Calibration, *, resume_on_focus: bool = False):
        super().__init__()
        self.start = start
        self.position = Fraction(start.column)
        self.columns = columns
        self.calibration = calibration
        self.resume_on_focus = resume_on_focus
        self.wheel = WheelCounter()

    def focus_changed(self, in_game: bool) -> None:
        if self.resume_on_focus and in_game and self.state == "paused":
            self.state = "armed"
        super().focus_changed(in_game)

    def add(self, delta: int) -> None:
        if self.state != "active" or not delta:
            return
        ratio = self.calibration.ratio
        direction = self.calibration.column_direction(sign(delta))
        if ratio is not None and ((self.position == 1 and direction < 0)
                                  or (self.position == self.columns and direction > 0)):
            remainder = self.wheel.remainder + delta
            self.wheel.remainder = remainder if sign(remainder) == -sign(delta) else 0
            return
        steps = self.wheel.add(delta)
        if not steps:
            return
        if ratio is not None:
            direction = self.calibration.column_direction(sign(steps))
            self.position += direction * abs(steps) * ratio
            if self.position <= 1 or self.position >= self.columns:
                self.position = max(Fraction(1), min(Fraction(self.columns), self.position))
                self.wheel.remainder = 0

    def remaining(self, target: int) -> Fraction:
        return target - self.position


class Capture(FocusSession):
    def __init__(self, start: Livery, kind: str):
        super().__init__()
        self.start = start
        self.kind = kind
        self.delta = 0
        self.reversed = False

    def add(self, delta: int) -> None:
        if self.state == "active" and delta:
            if self.delta and sign(delta) != sign(self.delta):
                self.reversed = True
            self.delta += delta

    def finish(self, end: Livery, columns: int) -> Measurement:
        if self.state != "paused" or self.reversed or not self.delta:
            raise ValueError("请完成一次单向滚动并切回工具；中途反向的样本需要重测。")
        if not 1 < self.start.column < columns or not 1 < end.column < columns:
            raise ValueError("样本碰到边界，请在列表中段重测。")
        return Measurement(self.kind, self.start.key, self.start.column, end.key, end.column, self.delta)
