from base64 import b64decode
import functools
import io
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RANKS = ["Initiate", "Operator", "Sentinel", "Daemon", "Warden", "Architect", "Sovereign", "ROOT"]
INTENSITIES = [
    [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0],
    [.33, .50, 0, .36], [.48, .64, 0, .52], [.756, .948, .60, .924], [1.2, 1.47, .8, 1.5],
]


class QuietFiles(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


@unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
class RankMedalBrowserTest(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietFiles, directory=ROOT))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.origin = f"http://127.0.0.1:{server.server_port}"
        self.runtime = sync_playwright().start()
        self.addCleanup(self.runtime.stop)

    def load(self, browser, **options):
        page = browser.new_page(**options)
        requests, errors = [], []
        page.on("request", lambda request: requests.append(request.url))
        page.on("pageerror", lambda error: errors.append(str(error)))
        # The designated guest lacks a hardware GPU. Let this browser exercise
        # the shader path with SwiftShader, as well as real fallback in a separate test.
        page.add_init_script("""
            const getContext = HTMLCanvasElement.prototype.getContext;
            HTMLCanvasElement.prototype.getContext = function (kind, options) {
              return getContext.call(this, kind, kind === "webgl2"
                ? {...options, failIfMajorPerformanceCaveat: false} : options);
            };
            window.medalDraws = 0;
            window.canvasMedalDraws = 0;
            if (window.WebGL2RenderingContext) {
              const draw = WebGL2RenderingContext.prototype.drawArrays;
              WebGL2RenderingContext.prototype.drawArrays = function (...args) {
                window.medalDraws++;
                return draw.apply(this, args);
              };
            }
            const clear = CanvasRenderingContext2D.prototype.clearRect;
            CanvasRenderingContext2D.prototype.clearRect = function (...args) {
              if (this.canvas.parentElement?.localName === "rank-medal-visual") window.canvasMedalDraws++;
              return clear.apply(this, args);
            };
        """)
        page.goto(f"{self.origin}/tests/rank-medal-gallery.html")
        page.wait_for_function("document.querySelectorAll('figure').length === 8")
        return page, requests, errors

    def test_root_lightning_uses_the_same_lighting_for_text_and_skull(self):
        browser = self.runtime.chromium.launch(executable_path="/usr/bin/chromium")
        self.addCleanup(browser.close)
        page, _, errors = self.load(browser, reduced_motion="reduce")
        traces = page.evaluate("""async () => {
            const assets = '/academy/static/assets/';
            const {createLightning} = await import(assets + 'rank-vfx-canvas.js');
            const skull = new Image();
            skull.src = assets + 'hardcore-skull.webp';
            await skull.decode();
            const root = document.querySelector('rank-medal-visual[data-rank=ROOT] img');
            await root.decode();
            const art = document.createElement('canvas');
            art.width = 112;
            art.height = 128;
            art.getContext('2d').drawImage(skull, 16, 8, 80, 112);
            const text = document.createElement('canvas');
            text.width = 128;
            text.height = 76;
            const glyphs = text.getContext('2d');
            glyphs.font = 'bold 42px sans-serif';
            glyphs.fillText('×2.2', 12, 52);
            const stroke = CanvasRenderingContext2D.prototype.stroke;
            let trace;
            CanvasRenderingContext2D.prototype.stroke = function (...args) {
                trace.push([this.strokeStyle, this.lineWidth, this.globalAlpha, this.shadowBlur, this.shadowColor]);
                return stroke.apply(this, args);
            };
            try {
                return [createLightning(root), createLightning(null, {mask: art}),
                    createLightning(null, {mask: text})].map(effect => {
                    effect.resize(128);
                    trace = [];
                    for (let frame = 0; frame < 90; frame++) effect.draw(frame / 30);
                    effect.destroy();
                    return trace;
                });
            } finally {
                CanvasRenderingContext2D.prototype.stroke = stroke;
            }
        }""")
        self.assertGreater(len(traces[0]), 50)
        self.assertEqual(traces[1:], [traces[0], traces[0]])
        self.assertEqual(errors, [])

    def test_art_and_motion_lifecycle(self):
        from PIL import Image, ImageChops, ImageFilter

        browser = self.runtime.chromium.launch(executable_path="/usr/bin/chromium", args=[
            "--use-angle=swiftshader", "--enable-unsafe-swiftshader"
        ])
        self.addCleanup(browser.close)
        page, requests, errors = self.load(browser, viewport={"width": 1366, "height": 768})
        canvas = page.locator("rank-medal-visual .rank-atmosphere")
        page.wait_for_function("document.querySelectorAll('[data-renderer=webgl2]').length === 4")
        self.assertEqual(canvas.count(), 4)
        self.assertEqual(page.locator("rank-medal-visual").evaluate_all("els => els.map(el => el.dataset.rank)"), RANKS)
        self.assertEqual(page.evaluate("""async () => {
            const {rankVisuals} = await import('/academy/static/assets/rank-medal.js');
            return Object.values(rankVisuals).map(rank => rank.intensity.map(value => Number(value.toFixed(3))));
        }"""), INTENSITIES)
        sizes = page.locator("figure .rank-medal").evaluate_all("""async imgs =>
            Promise.all(imgs.map(async img => {
              await img.decode();
              return [img.naturalWidth, img.naturalHeight, img.alt];
            }))
        """)
        self.assertEqual(sizes, [[768, 768, f"{name} medal"] for name in RANKS])
        emitters = page.evaluate("""async () => {
            const {rankVisuals} = await import('/academy/static/assets/rank-medal.js');
            return rankVisuals;
        }""")
        self.assertNotIn("base", emitters["Architect"])
        self.assertEqual(emitters["Architect"]["intensity"][2], 0)
        self.assertLess(emitters["Sovereign"]["intensity"][2], emitters["ROOT"]["intensity"][2])
        self.assertFalse(page.locator(".rank-electricity").count())
        self.assertEqual(page.locator(".rank-base-fire").evaluate_all(
            "layers => layers.map(layer => layer.parentElement.dataset.rank)"), ["Sovereign", "ROOT"])
        widths = page.locator("rank-medal-visual").evaluate_all(
            "medals => medals.map(medal => medal.getBoundingClientRect().width)")
        self.assertLess(max(widths[:4]), widths[4])
        self.assertEqual(widths[4:], sorted(set(widths[4:])))
        for name in RANKS:
            art = page.request.get(f"{self.origin}/academy/static/assets/medal-academy-{emitters[name]["art"]}.webp")
            with Image.open(io.BytesIO(art.body())) as image:
                alpha = image.getchannel("A")
                self.assertEqual(alpha.getextrema(), (0, 255))
                left, top, right, bottom = alpha.getbbox()
                self.assertTrue(0 < left < right < 768 and 0 < top < bottom < 768)
                visual = emitters[name]
                if "base" in visual:
                    self.assertLess(abs(visual["base"][1] - bottom / 768), .07)
                for x1, y1, x2, y2 in visual.get("eyes", ()):
                    x, y = round((x1 + x2) * 384), round((y1 + y2) * 384)
                    pixels = image.crop((x - 7, y - 7, x + 8, y + 8)).get_flattened_data()
                    channel, opposite = {"Warden": (2, 1), "Architect": (2, 0),
                                         "Sovereign": (2, 0), "ROOT": (0, 2)}[name]
                    self.assertTrue(any(pixel[channel] > 140 and pixel[channel] - pixel[opposite] > 50
                                        for pixel in pixels), f"{name} emitter at {x}, {y}")
                    if name == "ROOT":
                        # Sample the actual illuminated slit, beyond both the old
                        # outer origin and the bright metal directly above it.
                        for u, v in ((x1, y1), ((x1 + x2) / 2, (y1 + y2) / 2), (x2, y2)):
                            red, green, blue, _ = image.getpixel((round(u * 768), round(v * 768)))
                            self.assertGreater(red, 210)
                            self.assertGreater(min(green, blue), 130)

        root = page.locator('[data-rank="ROOT"]')
        art_box = root.locator("img").bounding_box()
        frame = root.screenshot(animations="disabled")
        page.wait_for_timeout(220)
        later = root.screenshot(animations="disabled")
        self.assertNotEqual(frame, later)
        with Image.open(io.BytesIO(frame)) as first, Image.open(io.BytesIO(later)) as second:
            # The beak and center of the lower jewel are solid, stationary artwork.
            for y in (.57, .80):
                box = tuple(round(part * first.width) for part in (.491, y, .509, y + .03))
                self.assertEqual(first.crop(box).tobytes(), second.crop(box).tobytes())
        self.assertEqual(root.locator("img").bounding_box(), art_box)

        output = os.environ.get("ACADEMY_VISUAL_DIR")
        if output:
            Path(output).mkdir(parents=True, exist_ok=True)
            for width, height in ((1366, 768), (1920, 1080)):
                page.set_viewport_size({"width": width, "height": height})
                page.screenshot(path=Path(output) / f"rank-medals-{width}.png")
            for name in RANKS[-4:]:
                page.locator(f'[data-rank="{name}"]').screenshot(path=Path(output) / f"rank-{name.lower()}.png")

        page.evaluate("""() => {
            const spacer = document.createElement('div');
            spacer.style.height = '160vh';
            document.querySelector('main').before(spacer);
        }""")
        page.wait_for_function("!document.querySelector('rank-medal-visual canvas')")
        stopped = page.evaluate("medalDraws")
        page.wait_for_timeout(180)
        self.assertEqual(page.evaluate("medalDraws"), stopped)
        page.locator("#gallery").scroll_into_view_if_needed()
        page.wait_for_function("stop => medalDraws > stop", arg=stopped)

        page.evaluate("""() => {
            Object.defineProperty(document, 'hidden', {value: true, configurable: true});
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        stopped = page.evaluate("medalDraws")
        page.wait_for_timeout(180)
        self.assertEqual(page.evaluate("medalDraws"), stopped)
        page.evaluate("""() => {
            delete document.hidden;
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.wait_for_function("stop => medalDraws > stop", arg=stopped)

        root.locator(".rank-atmosphere").evaluate("""canvas => {
            window.lostRankContext = canvas.getContext('webgl2').getExtension('WEBGL_lose_context');
            window.lostRankContext.loseContext();
        }""")
        page.wait_for_function("document.querySelector('[data-rank=ROOT]').dataset.renderer === 'canvas2d'")
        self.assertEqual(root.locator("canvas").count(), 2)
        before = page.evaluate("canvasMedalDraws")
        page.wait_for_function("start => canvasMedalDraws > start", arg=before)
        self.assertEqual(root.locator("img").evaluate("el => getComputedStyle(el).opacity"), "1")

        page.emulate_media(reduced_motion="reduce")
        page.wait_for_function("!document.querySelector('rank-medal-visual canvas')")
        self.assertEqual(page.locator("rank-medal-visual img:visible").count(), 8)
        if output:
            page.locator("main").screenshot(path=Path(output) / "rank-medals-reduced-motion.png")
        page.emulate_media(reduced_motion="no-preference")
        page.wait_for_function("document.querySelectorAll('[data-vfx=painted]').length === 4")
        set_mmr = """async (medal, mmr) => {
            const {setRankMedal} = await import('/academy/static/assets/rank-medal.js');
            setRankMedal(medal.querySelector('img'), {name: "ROOT"}, mmr);
        }"""
        root.evaluate(set_mmr, "100000")
        page.wait_for_function("""() => {
            const canvas = document.querySelector('[data-effects=charged][data-vfx=painted] .rank-electricity');
            return canvas && canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height)
              .data.some((value, index) => index % 4 === 3 && value > 80);
        }""")
        self.assertAlmostEqual(root.evaluate("medal => medal.visual.intensity[2]"), INTENSITIES[-1][2] * 1.5)
        self.assertGreater(root.evaluate("medal => medal.visual.intensity[3]"), INTENSITIES[-1][3])
        layers = root.evaluate("""async medal => {
            const effects = await import('/academy/static/assets/rank-vfx-canvas.js');
            const image = medal.querySelector('img');
            const flame = effects.createBaseFire(image, medal.visual, false);
            const arc = effects.createLightning(image);
            flame.resize(272);
            arc.resize(272);
            flame.draw(1.12);
            const first = flame.canvas.toDataURL();
            flame.draw(1.76);
            // Sample the completed channel during ignition, its peak, the fade and a quiet interval.
            const flashes = [.043, .13, 1.24, 3.66].map(time => {
              arc.draw(time);
              return arc.canvas.toDataURL();
            });
            return [first, flame.canvas.toDataURL(), ...flashes];
        }""")
        flame, later, ignition, electricity, tail, gap = [
            Image.open(io.BytesIO(b64decode(layer.split(",")[1]))) for layer in layers
        ]
        self.assertLess(ignition.getchannel("A").histogram()[0], 272 * 272)
        self.assertLess(sum(ignition.getchannel("A").histogram()[160:]),
                        sum(electricity.getchannel("A").histogram()[160:]))
        self.assertGreater(tail.getchannel("A").getextrema()[1], 25)
        self.assertLess(tail.getchannel("A").getextrema()[1], electricity.getchannel("A").getextrema()[1] * .72)
        self.assertIsNone(gap.getchannel("A").getbbox())
        self.assertNotEqual(flame.tobytes(), later.tobytes())
        fire_alpha = flame.getchannel("A")
        self.assertEqual(fire_alpha.crop((0, 0, 272, 134)).getbbox(), None)
        self.assertGreater(fire_alpha.crop((92, 231, 180, 256)).getextrema()[1], 130)
        art = page.request.get(f"{self.origin}/academy/static/assets/medal-academy-immortal.webp")
        with Image.open(io.BytesIO(art.body())) as image:
            silhouette = image.getchannel("A").resize((272, 272)).point(lambda alpha: 255 if alpha >= 128 else 0)
        rim = ImageChops.subtract(silhouette.filter(ImageFilter.MaxFilter(23)),
                                  silhouette.filter(ImageFilter.MinFilter(23)))
        bolt = Image.frombytes("L", (272, 272), bytes(
            255 if min(red, green, blue) > 150 and alpha > 80 else 0
            for red, green, blue, alpha in electricity.get_flattened_data()
        ))
        bright_pixels = bolt.histogram()[255]
        self.assertGreater(bright_pixels, 15)
        self.assertGreaterEqual(ImageChops.multiply(bolt, rim).histogram()[255], bright_pixels * .9)
        self.assertGreater(ImageChops.multiply(electricity.getchannel("A"), silhouette).getextrema()[1], 80)
        if output:
            root.screenshot(path=Path(output) / "rank-root-v.png")
        root.evaluate(set_mmr, "99999")
        self.assertEqual(root.locator(".rank-electricity").count(), 0)
        page.locator("#gallery").evaluate("element => element.remove()")
        stopped = page.evaluate("medalDraws")
        page.wait_for_timeout(180)
        self.assertEqual(page.evaluate("medalDraws"), stopped)
        self.assertEqual(errors, [])
        self.assertTrue(all(url.startswith(self.origin + "/") for url in requests))

    def test_reduced_motion_defers_resources_and_canvas2d_animates_without_webgl(self):
        browser = self.runtime.chromium.launch(executable_path="/usr/bin/chromium", args=["--disable-webgl"])
        self.addCleanup(browser.close)
        page, requests, errors = self.load(browser, reduced_motion="reduce")
        page.locator('[data-rank="ROOT"] img').evaluate("img => img.decode()")
        painted = page.locator('[data-rank="ROOT"]')
        page.wait_for_function("""() => performance.getEntriesByType('resource')
            .some(entry => entry.name.endsWith('/medal-effects-immortal.webp'))""")
        self.assertIn("medal-effects-immortal.webp", painted.evaluate(
            "(element) => getComputedStyle(element, '::after').backgroundImage"))
        self.assertEqual(page.locator('[data-rank="Daemon"]').evaluate(
            "(element) => getComputedStyle(element, '::after').backgroundImage"), "none")
        decorated = painted.screenshot()
        page.add_style_tag(content="rank-medal-visual::after { background-image: none !important; }")
        self.assertNotEqual(decorated, painted.screenshot())
        page.locator("style").last.evaluate("element => element.remove()")
        self.assertFalse(any("rank-vfx.js" in url for url in requests))
        with page.expect_response(lambda response: response.url.endswith("/rank-vfx.js")):
            page.emulate_media(reduced_motion="no-preference")
        page.wait_for_function("document.querySelectorAll('[data-renderer=canvas2d]').length === 4")
        self.assertEqual(page.locator("rank-medal-visual .rank-atmosphere").count(), 4)
        self.assertEqual(page.locator(".rank-base-fire").evaluate_all(
            "layers => layers.map(layer => layer.parentElement.dataset.rank)"), ["Sovereign", "ROOT"])
        sovereign_flame = page.locator('[data-rank="Sovereign"] .rank-base-fire')
        first_flame = sovereign_flame.evaluate("canvas => canvas.toDataURL()")
        page.wait_for_function("""first => {
            const flame = document.querySelector('[data-rank="Sovereign"] .rank-base-fire');
            return flame && flame.toDataURL() !== first;
        }""", arg=first_flame)
        output = os.environ.get("ACADEMY_VISUAL_DIR")
        for name in RANKS[-4:]:
            medal = page.locator(f'[data-rank="{name}"]')
            art_box = medal.locator("img").bounding_box()
            # Sample the eye band separately from the rear smoke and embers.
            eyes = {"x": art_box["x"] + art_box["width"] * .31,
                    "y": art_box["y"] + art_box["height"] * .42,
                    "width": art_box["width"] * .38, "height": art_box["height"] * .15}
            first = page.screenshot(clip=eyes)
            page.wait_for_timeout(180)
            self.assertNotEqual(first, page.screenshot(clip=eyes))
            self.assertEqual(medal.locator("img").bounding_box(), art_box)
        if output:
            for width, height in ((1366, 768), (1920, 1080)):
                page.set_viewport_size({"width": width, "height": height})
                page.screenshot(path=Path(output) / f"rank-medals-canvas-{width}.png")

        page.evaluate("""() => {
            const spacer = document.createElement('div');
            spacer.style.height = '160vh';
            document.querySelector('main').before(spacer);
        }""")
        page.wait_for_function("!document.querySelector('rank-medal-visual canvas')")
        stopped = page.evaluate("canvasMedalDraws")
        page.wait_for_timeout(180)
        self.assertEqual(page.evaluate("canvasMedalDraws"), stopped)
        page.locator("#gallery").scroll_into_view_if_needed()
        page.wait_for_function("stop => canvasMedalDraws > stop", arg=stopped)
        self.assertEqual(page.locator("rank-medal-visual img:visible").count(), 8)
        self.assertEqual(errors, [])
