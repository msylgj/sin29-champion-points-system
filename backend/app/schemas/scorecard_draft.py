"""记分纸草稿可暂存未完成的靶号区间，导出时另行严格校验。"""
import base64
import binascii
from io import BytesIO
import struct
from typing import Annotated, Literal
import unicodedata
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

from pydantic import BaseModel, ConfigDict, Field, field_validator


MAX_DRAFT_BODY = 28 * 1024 * 1024
MAX_WORKBOOK_BYTES = 10 * 1024 * 1024
MAX_BASE64_LENGTH = 4 * ((MAX_WORKBOOK_BYTES + 2) // 3)
MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_ZIP_ENTRIES = 1024
MAX_REVISION = 2**53 - 1  # JSON 在浏览器中也应能精确比较版本号。
MAX_RANGE_VALUE = 1_000_000
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

WorkbookKind = Literal["station", "team"]
Round = Literal["1/64", "1/32", "1/16", "1/8", "1/4", "1/2", "bronze", "gold"]
RangeValue = (
    Annotated[int, Field(strict=True, ge=-MAX_RANGE_VALUE, le=MAX_RANGE_VALUE)]
    | Annotated[float, Field(strict=True, allow_inf_nan=False, ge=-MAX_RANGE_VALUE, le=MAX_RANGE_VALUE)]
    | Literal[""]
)


class DraftGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["individual", "team", "mixed_team"] = "individual"
    bowType: str = Field(strict=True, min_length=1, max_length=50)
    distance: str = Field(strict=True, min_length=1, max_length=10)
    genderGroup: Literal["men", "women", "mixed"]
    participantCount: int = Field(strict=True, ge=0)
    fingerprint: str = Field(strict=True, min_length=71, max_length=71, pattern=r"^sha256:[0-9a-f]{64}$")
    ranges: dict[Round, tuple[RangeValue, RangeValue]] = Field(max_length=8)


class WorkbookUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: str = Field(strict=True, min_length=6, max_length=255)
    data: str = Field(strict=True, min_length=1, max_length=MAX_BASE64_LENGTH)

    @field_validator("filename")
    @classmethod
    def validate_filename(cls, filename: str) -> str:
        if (
            not filename.lower().endswith(".xlsx")
            or not filename[:-5].strip(" .")
            or filename != filename.strip()
            or any(c in '<>:"/\\|?*' or unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in filename)
            or len(filename.encode("utf-8")) > 255
        ):
            raise ValueError("文件名必须是安全的 .xlsx 文件名")
        return filename

    def decode_xlsx(self) -> bytes:
        try:
            content = base64.b64decode(self.data, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("工作簿 Base64 无效") from None
        if len(content) > MAX_WORKBOOK_BYTES:
            raise ValueError("工作簿最多 10 MiB")
        _validate_xlsx(content)
        return content


class DraftUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    revision: int = Field(strict=True, ge=0, le=MAX_REVISION)
    groups: list[DraftGroup] = Field(max_length=300)
    workbooks: dict[WorkbookKind, WorkbookUpload] = Field(default_factory=dict, max_length=2)

    @field_validator("groups")
    @classmethod
    def unique_groups(cls, groups: list[DraftGroup]) -> list[DraftGroup]:
        identities = {(g.format, g.bowType, g.distance, g.genderGroup) for g in groups}
        if len(identities) != len(groups):
            raise ValueError("组别重复")
        return groups


class DraftMetadata(BaseModel):
    revision: int = 0
    station_filename: str | None = None
    team_filename: str | None = None
    groups: list[DraftGroup] = Field(default_factory=list)


def _directory_start(content: bytes) -> int:
    """在 ZipFile 构建 ZipInfo 列表前，按目录记录实际计数（不信任尾记录的数量）。"""
    end = content.rfind(b"PK\x05\x06", max(0, len(content) - 22 - 65535))
    if end < 0 or end + 22 > len(content):
        raise BadZipFile
    # 不允许 ZIP64 尾记录覆盖已经检查的标准目录偏移与条目数；本接口大小用不到 ZIP64 目录。
    if end >= 20 and content[end - 20:end - 16] == b"PK\x06\x07":
        raise BadZipFile
    disk, directory_disk, disk_count, count, size, start, comment = struct.unpack_from("<4x4H2IH", content, end)
    if (
        disk or directory_disk or disk_count != count or not 0 < count <= MAX_ZIP_ENTRIES
        or end + 22 + comment != len(content) or start + size != end
    ):
        raise BadZipFile
    offset = start
    for _ in range(count):
        if offset + 46 > end or content[offset:offset + 4] != b"PK\x01\x02":
            raise BadZipFile
        offset += 46 + sum(struct.unpack_from("<3H", content, offset + 28))
    if offset != end:
        raise BadZipFile
    return start


def _validate_xlsx(content: bytes) -> None:
    """只检查 ZIP 目录/本地头及必要部件，不读部件内容、解压、执行或解析 XML。"""
    encrypted = 0x0001 | 0x0040 | 0x2000
    try:
        directory_start = _directory_start(content)
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            if sum(entry.file_size for entry in entries) > MAX_UNCOMPRESSED_BYTES:
                raise BadZipFile
            names = set()
            required = {"[Content_Types].xml", "xl/workbook.xml"}
            for entry in entries:
                name = entry.orig_filename
                offset = entry.header_offset
                if (
                    name in names or not name or name.startswith("/") or "\\" in name or "\x00" in name
                    or ".." in name.split("/") or entry.flag_bits & encrypted
                    or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                    or (entry.compress_type == ZIP_STORED and entry.compress_size != entry.file_size)
                    or not 0 <= offset <= directory_start - 30
                ):
                    raise BadZipFile
                flags, compression = struct.unpack_from("<HH", content, offset + 6)
                if flags != entry.flag_bits or compression != entry.compress_type:
                    raise BadZipFile
                if not flags & 0x0008:  # 数据描述符模式下，本地头不一定带有效的大小。
                    compressed_size, file_size = struct.unpack_from("<II", content, offset + 18)
                    # 0xffffffff 表示本地头使用 ZIP64 扩展，大小仍以中央目录为准。
                    if compressed_size not in (entry.compress_size, 0xFFFFFFFF) or file_size not in (
                        entry.file_size, 0xFFFFFFFF,
                    ):
                        raise BadZipFile
                names.add(name)
                if entry.file_size:
                    required.discard(name)
                # zipfile 校验本地头、名称和压缩数据段是否重叠；不调用 read。
                with archive.open(entry):
                    pass
            if required:
                raise BadZipFile
    except (BadZipFile, ValueError, RuntimeError, NotImplementedError, EOFError, struct.error):
        raise ValueError("工作簿不是有效或大小受限的未加密 XLSX") from None
