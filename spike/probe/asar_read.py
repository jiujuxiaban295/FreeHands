"""List or extract entries of an Electron asar archive (read-only)."""
import json, struct, sys

def load(path):
    f = open(path, 'rb')
    _, header_size, _, json_len = struct.unpack('<4I', f.read(16))
    header = json.loads(f.read(json_len))
    return f, 8 + header_size, header

def walk(node, prefix=''):
    for name, child in node.get('files', {}).items():
        p = prefix + '/' + name if prefix else name
        yield p, child
        if 'files' in child:
            yield from walk(child, p)

def read(f, base, node):
    f.seek(base + int(node['offset']))
    return f.read(node['size'])

if __name__ == '__main__':
    path, cmd = sys.argv[1], sys.argv[2]
    f, base, header = load(path)
    if cmd == 'find':
        pat = sys.argv[3].lower()
        maxdepth = int(sys.argv[4]) if len(sys.argv) > 4 else 99
        for p, n in walk(header):
            if pat in p.lower() and p.count('/') <= maxdepth:
                print(('d ' if 'files' in n else 'f ') + p)
    elif cmd == 'cat':
        node = header
        for part in sys.argv[3].split('/'):
            node = node['files'][part]
        if node.get('unpacked'):
            print('(unpacked: read from app.asar.unpacked)')
        else:
            sys.stdout.write(read(f, base, node).decode('utf-8', 'replace'))
