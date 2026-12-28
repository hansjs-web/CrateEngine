"""Zero-dependency ISO/IEC 18004 SVG QR Code generator (Versions 2-5, Level L, Byte Mode)."""


def _gf_tables():
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_GF_EXP, _GF_LOG = _gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_encode(data: list[int], nsym: int) -> list[int]:
    gen = [1]
    for i in range(nsym):
        nxt = [0] * (len(gen) + 1)
        factor = _GF_EXP[i]
        for j, g in enumerate(gen):
            nxt[j] ^= g
            nxt[j + 1] ^= _gf_mul(g, factor)
        gen = nxt

    res = list(data) + [0] * nsym
    for i in range(len(data)):
        coef = res[i]
        if coef != 0:
            for j in range(1, len(gen)):
                res[i + j] ^= _gf_mul(gen[j], coef)
    return res[len(data):]


def _format_bits_level_l(mask_id: int) -> int:
    data = (0b01 << 3) | (mask_id & 0x7)
    rem = data << 10
    for b in range(14, 9, -1):
        if rem & (1 << b):
            rem ^= 0x537 << (b - 10)
    return ((data << 10) | rem) ^ 0x5412


def _mask_fn(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    return (((r + c) % 2 + (r * c) % 3) % 2) == 0


def make_qr_svg(text: str, box_px: int = 176) -> str:
    payload = text.encode("utf-8")
    n_bytes = len(payload)

    specs = [
        (2, 25, 34, 10, [6, 18]),
        (3, 29, 55, 15, [6, 22]),
        (4, 33, 80, 20, [6, 26]),
        (5, 37, 108, 26, [6, 30]),
    ]
    chosen = None
    for sp in specs:
        if n_bytes + 2 <= sp[2]:
            chosen = sp
            break
    if not chosen:
        payload = payload[:100]
        n_bytes = len(payload)
        chosen = specs[-1]

    _, size, data_cw, ec_cw, aligns = chosen

    bits = [0, 1, 0, 0]
    for shift in range(7, -1, -1):
        bits.append((n_bytes >> shift) & 1)
    for b in payload:
        for shift in range(7, -1, -1):
            bits.append((b >> shift) & 1)
    cap_bits = data_cw * 8
    for _ in range(min(4, cap_bits - len(bits))):
        bits.append(0)
    while len(bits) % 8 != 0:
        bits.append(0)
    pad_seq = (0xEC, 0x11)
    p_idx = 0
    while len(bits) < cap_bits:
        pb = pad_seq[p_idx % 2]
        p_idx += 1
        for shift in range(7, -1, -1):
            bits.append((pb >> shift) & 1)

    codewords = []
    for i in range(0, len(bits), 8):
        val = 0
        for b in bits[i: i + 8]:
            val = (val << 1) | b
        codewords.append(val)

    ec_words = _rs_encode(codewords, ec_cw)
    all_bits = []
    for cw in codewords + ec_words:
        for shift in range(7, -1, -1):
            all_bits.append((cw >> shift) & 1)
    all_bits.extend([0] * 7)

    grid = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def set_mod(r: int, c: int, val: int):
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = 1 if val else 0
            reserved[r][c] = True

    def place_finder(top: int, left: int):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                rr, cc = top + dr, left + dc
                if 0 <= rr < size and 0 <= cc < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    border = dr in (0, 6) or dc in (0, 6)
                    core = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_mod(rr, cc, 1 if (in_outer and (border or core)) else 0)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    for ar in aligns:
        for ac in aligns:
            if reserved[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0
                    set_mod(ar + dr, ac + dc, val)

    for i in range(8, size - 8):
        if not reserved[6][i]:
            set_mod(6, i, 1 if i % 2 == 0 else 0)
        if not reserved[i][6]:
            set_mod(i, 6, 1 if i % 2 == 0 else 0)

    set_mod(size - 8, 8, 1)
    for i in range(9):
        reserved[8][i] = True
        reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        row_iter = range(size - 1, -1, -1) if upward else range(size)
        for r in row_iter:
            for dc in (0, -1):
                c = col + dc
                if not reserved[r][c]:
                    b = all_bits[bit_idx] if bit_idx < len(all_bits) else 0
                    grid[r][c] = b
                    bit_idx += 1
        upward = not upward
        col -= 2

    def write_format(target_grid, mask_id: int):
        fbits = _format_bits_level_l(mask_id)
        tl_coords = [
            (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
            (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
        ]
        for idx_b, (rr, cc) in enumerate(tl_coords):
            target_grid[rr][cc] = (fbits >> (14 - idx_b)) & 1
        tr_bl_coords = [
            (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
            (size - 5, 8), (size - 6, 8), (size - 7, 8),
            (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
            (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
        ]
        for idx_b, (rr, cc) in enumerate(tr_bl_coords):
            target_grid[rr][cc] = (fbits >> (14 - idx_b)) & 1

    best_grid = None
    best_pen = 10**9
    for m_id in range(8):
        cand = [row[:] for row in grid]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c] and _mask_fn(m_id, r, c):
                    cand[r][c] ^= 1
        write_format(cand, m_id)
        pen = 0
        for r in range(size):
            run = 1
            for c in range(1, size):
                if cand[r][c] == cand[r][c - 1]:
                    run += 1
                    if run == 5:
                        pen += 3
                    elif run > 5:
                        pen += 1
                else:
                    run = 1
        for c in range(size):
            run = 1
            for r in range(1, size):
                if cand[r][c] == cand[r - 1][c]:
                    run += 1
                    if run == 5:
                        pen += 3
                    elif run > 5:
                        pen += 1
                else:
                    run = 1
        if pen < best_pen:
            best_pen = pen
            best_grid = cand

    quiet = 3
    total = size + quiet * 2
    rects = []
    for r in range(size):
        for c in range(size):
            if best_grid[r][c]:
                rects.append(f'<rect x="{c + quiet}" y="{r + quiet}" width="1" height="1"/>')

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="{box_px}" height="{box_px}" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{total}" fill="#ffffff" rx="2"/>'
        f'<g fill="#0b0d12">{"".join(rects)}</g></svg>'
    )
