import struct
import sys
import zipfile


def uleb(data, pos):
    result = 0
    shift = 0
    while True:
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, pos
        shift += 7


def dex_class_defs(dex):
    string_ids_size, string_ids_off = struct.unpack_from("<II", dex, 56)
    type_ids_size, type_ids_off = struct.unpack_from("<II", dex, 64)
    class_defs_size, class_defs_off = struct.unpack_from("<II", dex, 96)

    # read all strings
    strings = []
    for i in range(string_ids_size):
        (off,) = struct.unpack_from("<I", dex, string_ids_off + 4 * i)
        # skip uleb128 length
        _, p = uleb(dex, off)
        end = dex.index(b"\x00", p)
        strings.append(dex[p:end].decode("utf-8", "replace"))

    types = []
    for i in range(type_ids_size):
        (sid,) = struct.unpack_from("<I", dex, type_ids_off + 4 * i)
        types.append(strings[sid])

    classes = []
    for i in range(class_defs_size):
        (cidx,) = struct.unpack_from("<I", dex, class_defs_off + 32 * i)
        classes.append(types[cidx])
    return classes


if len(sys.argv) < 2:
    raise SystemExit("Использование: python tests/dex_check.py путь-к-APK")
apk = zipfile.ZipFile(sys.argv[1])
dex = apk.read("classes.dex")
classes = dex_class_defs(dex)
print("classes defined:", len(classes))
zx = [c for c in classes if "com/google/zxing" in c]
print("zxing class defs:", len(zx))
for c in zx[:8]:
    print("  ", c)
print("MultiFormatReader defined:", "Lcom/google/zxing/MultiFormatReader;" in classes)
print("PlanarYUVLuminanceSource defined:", "Lcom/google/zxing/PlanarYUVLuminanceSource;" in classes)
