"""Render the existing product's WebGL orange into a transparent Slint sprite sheet.

This is an optional development tool. Neither Playwright nor a web renderer is
needed on an installed workstation. Run from the repository root after editing the rig.
"""

from base64 import b64decode
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from playwright.sync_api import sync_playwright


class Assets(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def main():
    root = Path(__file__).resolve().parents[1]
    with ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(Assets, directory=str(root / "app/static"))
    ) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            atlas = page.evaluate("""async () => {
                const {AutoDevOrbScene} = await import('/orb-scene.js');
                const {sampleGarden} = await import('/garden-motion.js');
                document.body.innerHTML='<div class="sidebar-character-stage"><div id="orange" style="width:220px;height:200px"></div></div>';
                const scene = new AutoDevOrbScene({
                    root:document.querySelector('#orange'), options:{gardenSeed:17},
                    pointer:{targetX:0,targetY:0,near:false},setVisible(){},state:'idle'
                });
                cancelAnimationFrame(scene.frame);
                const sheet=document.createElement('canvas');
                sheet.width=12*220; sheet.height=12*200;
                const context=sheet.getContext('2d');
                // One complete sway / two jumps, 144 distinct poses. Fade the gesture
                // back into the resting pose, keeping the same contact and lighting.
                const period=2*Math.PI/1.04;
                const rest=sampleGarden({mode:'idle',elapsed:0,variant:17});
                for(let i=0;i<144;i++){
                    const t=i*period/144;
                    scene.director.clock=t*1000;
                    const frame=sampleGarden({mode:'idle',elapsed:t*1000,variant:17});
                    const phase=Math.min(1, Math.max(0,(t-4.7)/(period-4.7)));
                    const mix=phase*phase*(3-2*phase);
                    for(const k of Object.keys(frame.body)) if(typeof frame.body[k]==='number'){
                        frame.body[k]+=mix*(rest.body[k]-frame.body[k]);
                    }
                    scene.renderGardenFrame(frame,t*1000,1000/24);
                    context.drawImage(scene.canvas,(i%12)*220,Math.floor(i/12)*200,220,200);
                }
                scene.destroy();
                return sheet.toDataURL('image/webp',.93).split(',')[1];
            }""")
            browser.close()
        server.shutdown()
    output = root / "desktop/ui/companion.webp"
    output.write_bytes(b64decode(atlas))
    print(output.name, output.stat().st_size)


if __name__ == "__main__":
    main()
