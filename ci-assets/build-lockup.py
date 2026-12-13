"""Build the Moalgebry login-screen and About lockups from the vector emblem."""
from io import BytesIO
import base64
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PKG = Path('/home/sandbox/work/moalgebry-os/mods/87-branding-package/package')
TEXT = 'MOALGEBRY'
CANDIDATES = (
    '/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf',
    '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
)

emblem = Image.open('/tmp/emblem-512.png').convert('RGBA')


def cap_box(font):
    box = font.getbbox('M')
    return box[3] - box[1], box[1]


def build(scale: float, colour=(255, 255, 255, 255)) -> Image.Image:
    width = int(round(300 * scale))
    height = int(round(61 * scale))
    emblem_h = int(round(57 * scale))
    word_x0 = int(round(78 * scale))
    span = width - word_x0
    target_cap = int(round(31 * scale))

    chosen = None
    for path in CANDIDATES:
        for size in range(target_cap * 3, target_cap, -1):
            font = ImageFont.truetype(path, size)
            cap, _ = cap_box(font)
            if cap > target_cap:
                continue
            natural = sum(font.getlength(ch) for ch in TEXT)
            gap = (span - natural) / (len(TEXT) - 1)
            if gap >= 1.5 * scale:
                chosen = (font, cap, natural, gap)
                break
        if chosen:
            break
    if chosen is None:
        raise SystemExit('no font size fits the wordmark')

    font, cap, natural, gap = chosen
    canvas = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    canvas.alpha_composite(
        emblem.resize((emblem_h, emblem_h), Image.LANCZOS),
        (0, (height - emblem_h) // 2),
    )
    draw = ImageDraw.Draw(canvas)
    x = float(word_x0)
    top = (height - cap) // 2
    _, offset = cap_box(font)
    for char in TEXT:
        draw.text((x, top - offset), char, font=font, fill=colour)
        x += font.getlength(char) + gap
    return canvas


greeter = build(1.0)
greeter.save(PKG / 'usr/share/pixmaps/moalgebry-greeter-logo.png')
lockup = build(5.3333)
lockup.save('/tmp/lockup-1600.png')
lockup_light = build(5.3333, (31, 31, 31, 255))
lockup_light.save('/tmp/lockup-1600-light.png')

preview = Image.new('RGBA', greeter.size, (26, 35, 51, 255))
preview.alpha_composite(greeter)
preview.resize((greeter.width * 3, greeter.height * 3), Image.LANCZOS).save('/tmp/greeter-preview2.png')

def encode(image):
    buffer = BytesIO()
    image.save(buffer, format='PNG')
    return base64.b64encode(buffer.getvalue()).decode('ascii')
def svg_for(image):
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'width="400" height="82" viewBox="0 0 2158.7961 445" role="img" aria-label="MOALGEBRY">\n'
        f'  <image x="0" y="0" width="2158.7961" height="445" '
        f'xlink:href="data:image/png;base64,{encode(image)}"/>\n'
        '</svg>\n'
    )


(PKG / 'usr/share/pixmaps/moalgebry-logo-text.svg').write_text(
    svg_for(lockup_light), encoding='utf-8')
(PKG / 'usr/share/pixmaps/moalgebry-logo-text-dark.svg').write_text(
    svg_for(lockup), encoding='utf-8')

print('greeter', greeter.size, 'lockup', lockup.size)
