from PIL import Image, ImageChops, ImageFilter


def compare(path_a, path_b, out_path, threshold=16, ignore_noise=True):
    a = Image.open(path_a).convert("RGB")
    b = Image.open(path_b).convert("RGB")
    W, H = max(a.width, b.width), max(a.height, b.height)
    ca = Image.new("RGB", (W, H), (255, 255, 255)); ca.paste(a, (0, 0))
    cb = Image.new("RGB", (W, H), (255, 255, 255)); cb.paste(b, (0, 0))
    diff = ImageChops.difference(ca, cb).convert("L")
    mask = diff.point(lambda v: 255 if v > threshold else 0)
    if ignore_noise:  # morphological opening removes isolated anti-aliasing speckles
        mask = mask.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    changed = mask.histogram()[255]
    base = Image.blend(ca, Image.new("RGB", (W, H), (255, 255, 255)), 0.55)
    overlay = Image.composite(Image.new("RGB", (W, H), (255, 0, 0)), base, mask)
    overlay.save(out_path)
    return {"changed": changed, "total": W * H, "percent": round(changed / (W * H) * 100, 3),
            "size_a": [a.width, a.height], "size_b": [b.width, b.height],
            "size_mismatch": (a.size != b.size)}