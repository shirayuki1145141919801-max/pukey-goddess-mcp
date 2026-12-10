"""Read-only Unreal object and widget reader for the verified Steam build."""

from dataclasses import dataclass
from functools import lru_cache
from struct import iter_unpack, unpack, unpack_from


SHIPPING_SHA256 = "498b3bd52c0a5b8131d474858ada084de1a419ed41862414fde3948dd8784297"
NAME_BLOCKS_RVA = 0x8848990
OBJECT_ARRAY_RVA = 0x8916980
READ_ONLY_DATA_RVA = 0x68ED000
WRITABLE_DATA_RVA = 0x8627000
OBJECTS_PER_CHUNK = 65_536
OBJECT_ITEM_SIZE = 24


class LayoutError(Exception):
    """The current state could not be decoded with the supported layout."""


@dataclass(frozen=True)
class Object:
    address: int
    flags: int
    index: int
    type_address: int
    name_id: int
    outer: int


@dataclass(frozen=True)
class Property:
    kind: str
    offset: int
    size: int
    address: int


class Unreal:
    def __init__(self, read, base):
        self.read = read
        self.base = base
        block_table = base + NAME_BLOCKS_RVA
        count = self.number(block_table - 8, "I") + 1
        if not 1 <= count <= 8192:
            raise LayoutError("Unreal name storage is not initialized.")
        self.name_blocks = unpack(f"<{count}Q", read(block_table, count * 8))
        if self.name(0) != "None":
            raise LayoutError("Unreal name storage did not pass validation.")

        table, self.count, _, chunk_count, chunk_capacity = unpack(
            "<QIIII", read(base + OBJECT_ARRAY_RVA, 24)
        )
        required = (self.count + OBJECTS_PER_CHUNK - 1) // OBJECTS_PER_CHUNK
        if not 1 <= required <= chunk_count <= chunk_capacity <= 1024:
            raise LayoutError("Unreal object storage is not initialized.")
        self.chunks = unpack(f"<{required}Q", read(table, required * 8))
        if self.class_name(self.indexed(2)) != "Package":
            raise LayoutError("Unreal object storage did not pass validation.")

        # Caches belong to a single snapshot. Objects may be collected or reused later.
        self.obj = lru_cache(maxsize=None)(self.obj)
        self.name = lru_cache(maxsize=None)(self.name)
        self.properties = lru_cache(maxsize=None)(self.properties)

    def number(self, address, kind="Q"):
        widths = {"B": 1, "H": 2, "I": 4, "i": 4, "Q": 8, "f": 4, "d": 8}
        return unpack("<" + kind, self.read(address, widths[kind]))[0]

    def name(self, name_id):
        block, offset = divmod(name_id, 1 << 16)
        if block >= len(self.name_blocks):
            return None
        address = self.name_blocks[block] + offset * 2
        header = self.number(address, "H")
        length, wide = header >> 6, header & 1
        if not length:
            return None
        return self.read(address + 2, length * (2 if wide else 1)).decode(
            "utf-16-le" if wide else "utf-8", errors="replace"
        )

    def object_item(self, index):
        if not 0 <= index < self.count:
            return 0
        chunk, offset = divmod(index, OBJECTS_PER_CHUNK)
        return self.chunks[chunk] + offset * OBJECT_ITEM_SIZE

    def indexed(self, index, serial=None):
        item = self.object_item(index)
        if not item:
            return 0
        if serial is not None and (not serial or self.number(item + 16, "I") != serial):
            return 0
        address = self.number(item + 8)
        info = self.obj(address)
        return address if info and info.index == index else 0

    def weak_object(self, address):
        index, serial = unpack("<II", self.read(address, 8))
        return self.indexed(index, serial)

    def objects(self):
        for chunk_id, chunk in enumerate(self.chunks):
            start = chunk_id * OBJECTS_PER_CHUNK
            count = min(OBJECTS_PER_CHUNK, self.count - start)
            raw = self.read(chunk, count * OBJECT_ITEM_SIZE)
            for index, (_, address, _) in enumerate(iter_unpack("<QQQ", raw), start):
                if not address:
                    continue
                obj = self.obj(address)
                if obj and obj.index == index and not obj.flags & 0x30:
                    yield obj

    def obj(self, address):
        if not address or not 0x10000 <= address < 1 << 47 or address & 7:
            return None
        try:
            vtable, flags, index, cls, name, _, outer = unpack("<QIIQIIQ", self.read(address, 40))
        except OSError:
            return None
        if not READ_ONLY_DATA_RVA <= vtable - self.base < WRITABLE_DATA_RVA or index >= self.count:
            return None
        return Object(address, flags, index, cls, name, outer)

    def object_name(self, address):
        obj = self.obj(address)
        return self.name(obj.name_id) if obj else None

    def class_name(self, address):
        obj = self.obj(address)
        return self.object_name(obj.type_address) if obj else None

    def properties(self, class_address):
        result = {}
        seen_classes = set()
        while class_address and class_address not in seen_classes and len(seen_classes) < 32:
            seen_classes.add(class_address)
            raw = self.read(class_address + 0x40, 32)
            parent, _, prop, instance_size = unpack("<QQQI4x", raw)
            seen_fields = set()
            while prop and prop not in seen_fields and len(seen_fields) < 1024:
                seen_fields.add(prop)
                raw = self.read(prop, 0x48)
                kind_ptr = unpack_from("<Q", raw, 8)[0]
                _, next_prop, name_id = unpack_from("<QQI", raw, 0x10)
                size = unpack_from("<I", raw, 0x34)[0]
                offset = unpack_from("<I", raw, 0x44)[0]
                if 0 < size <= instance_size and offset + size <= instance_size:
                    kind = self.name(self.number(kind_ptr + 8, "I"))
                    name = self.name(name_id)
                    if name and kind:
                        result.setdefault(name, Property(kind, offset, size, prop))
                prop = next_prop
            class_address = parent
        return result

    def fields(self, address):
        obj = self.obj(address)
        return self.properties(obj.type_address) if obj else {}

    def field(self, address, name):
        prop = self.fields(address).get(name)
        if prop is None:
            return None
        data = address + prop.offset
        if prop.kind in ("ObjectProperty", "ClassProperty"):
            value = self.number(data)
            return value if self.obj(value) else None
        if prop.kind == "WeakObjectProperty":
            return self.weak_object(data) or None
        if prop.kind in ("IntProperty", "UInt32Property", "ByteProperty", "EnumProperty", "FloatProperty"):
            return self.number(data, {"IntProperty": "i", "UInt32Property": "I", "FloatProperty": "f"}.get(prop.kind, "B"))
        if prop.kind == "BoolProperty":
            _, byte, _, mask = self.read(prop.address + 0x70, 4)
            return bool(self.number(data + byte, "B") & mask)
        if prop.kind == "TextProperty":
            return self.text(data)
        if prop.kind == "StrProperty":
            return self.string(data)
        return None

    def pointer_array(self, address, limit=256):
        start, length, capacity = unpack("<QII", self.read(address, 16))
        if not 0 <= length <= capacity <= 65_536:
            raise LayoutError("An Unreal array changed during the read.")
        count = min(length, limit)
        return unpack(f"<{count}Q", self.read(start, count * 8)) if count else ()

    def array_field(self, address, name, limit=256):
        prop = self.fields(address).get(name)
        if not prop or prop.kind != "ArrayProperty":
            return ()
        return self.pointer_array(address + prop.offset, limit)

    def string(self, address):
        start, length, capacity = unpack("<QII", self.read(address, 16))
        if not 0 < length <= capacity <= 8192 or not 0x10000 <= start < 1 << 47:
            return ""
        raw = self.read(start, length * 2)
        if not raw.endswith(b"\0\0"):
            return ""
        value = raw[:-2].decode("utf-16-le", errors="replace")
        return value if all(char.isprintable() or char in "\r\n\t" for char in value) else ""

    def text(self, address):
        data = self.number(address)
        if not data:
            return ""
        history = self.number(data) - self.base
        if history == 0x693E860:  # Empty text singleton.
            return ""
        if history == 0x693F218:  # String-table entry with a localized display string.
            entry = self.number(data + 0x18)
            translated = self.number(entry + 0x28) if entry else 0
            if translated and (value := self.string(translated + 8)):
                return value
            return self.string(entry + 0x10) if entry else ""
        if not READ_ONLY_DATA_RVA <= history < WRITABLE_DATA_RVA:
            return ""
        # Literal and formatted text cache their display text directly.
        for offset in (0x18, 0x08, 0x20, 0x10, 0x28):
            try:
                if value := self.string(data + offset):
                    return value
            except OSError:
                continue
        return ""
