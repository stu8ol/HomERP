"""Optional browser test. Start an isolated copy, never the user's database."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from shutil import copytree, copy
import subprocess
import sys


def run():
    import threading
    from werkzeug.serving import make_server
    from playwright.sync_api import sync_playwright
    import app
    from erp import shopping
    from erp.database import Base,engine
    Base.metadata.create_all(engine)
    shopping.request_json=lambda *args:dict(items=[])
    shopping.add_manual('Apples',3,'item')
    shopping.add_manual('Soap')
    shopping.resolve(2,'toggle')
    server=make_server('127.0.0.1',0,app.app)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'),args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda e: errors.append(str(e)))
        page.set_default_timeout(4000)
        page.goto(f'http://127.0.0.1:{server.server_port}/shopping/shop')
        assert 'Local saving on' in page.inner_text('#status')
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        def tap(label):
            page.get_by_role('button',name=label,exact=True).tap()
        ctx.set_offline(True)
        tap('Collect Apples')
        tap('Uncheck Apples')
        tap('Collect Apples')
        tap('Uncheck Soap')
        assert '2 unsynced' in page.inner_text('#status')
        with page.expect_download() as dl:
            page.locator('#copy').tap()
        content=Path(dl.value.path()).read_text()
        assert '[x] Apples 3 item' in content and '[ ] Soap' in content
        tap('Sync with home')
        page.get_by_text('Sync failed',exact=False).wait_for()
        assert {i.name:i.checked for i in shopping.list_items()}=={'Apples':False,'Soap':True}
        ctx.set_offline(False)
        page.reload()
        assert page.locator('#done .item-name').inner_text()=='Apples'
        tap('Sync with home')
        page.get_by_text('Synced. Refresh',exact=False).wait_for()
        assert {i.name:i.checked for i in shopping.list_items()}=={'Apples':True,'Soap':False}
        tap('Collect Soap')
        shopping.resolve(2,'delete')
        tap('Sync with home')
        page.get_by_text('List changed.',exact=False).wait_for()
        page.reload()
        assert 'Soap' in page.inner_text('#conflicts')
        page.on('dialog',lambda dialog: dialog.accept())
        tap('Discard this phone edit')
        assert '0 unsynced' in page.inner_text('#status')
        assert not errors,errors
        browser.close()
    server.shutdown()
    print('Offline shopping passed')


if __name__=='__main__':
    root=Path(__file__).resolve().parents[1]
    with TemporaryDirectory() as tmp:
        for name in ('templates','static','erp'):
            copytree(root/name,Path(tmp)/name)
        copy(root/'app.py',tmp)
        copy(__file__,Path(tmp)/'check.py')
        subprocess.run([sys.executable,'-c','from check import run; run()'],cwd=tmp,
                       env={**os.environ,'OPENAI_API_KEY':''},check=True)
