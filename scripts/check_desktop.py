"""Drive the installed Windows workbench in an isolated browser profile.

The runner needs Playwright and Edge. The installed application needs neither
the runner's Python nor a real model account. Never use a personal Sodus home.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time


def serve(runtime: Path, lab: Path):
    from sodus import config, workbench
    from sodus.cli import main
    from sodus.cli.client import PORT

    assert Path(workbench.__file__).resolve().is_relative_to(runtime)
    assert config.HOME == lab / "state" and PORT != 4199
    assert all(path.is_relative_to(runtime) for path, _ in workbench._STATIC.values())
    # Only replace the action of opening a user's default browser. The real
    # configuration, UI, local HTTP handler and installed backend stay in place.
    def open_window(url):
        (lab / "address").write_text(url, encoding="utf8")
    workbench._open = open_window
    main(["setup", "--open"])


def fixture():
    if "--version" in sys.argv:
        print("offline-test")
    elif "login" in sys.argv:
        print("Logged in using ChatGPT")
    else:
        text = sys.stdin.read()
        assert "EXPORT-9" in text and "keep Chinese" in text
        Path("receipt.txt").open("x",encoding="utf8").write("EXPORT-9")
        for item in [dict(type="thread.started",thread_id="demo-thread"),
                     dict(type="item.completed",item=dict(type="agent_message",text="ok")),
                     dict(type="turn.completed",usage=dict(input_tokens=10,output_tokens=1))]:
            print(json.dumps(item))


def exercise(lab: Path, runtime: Path, browser):
    project = lab / "新用户 示例"
    profile = lab / "person"
    host = profile / ".codex"
    state = lab / "state"
    for folder in (project,host,state,profile/"Local",profile/"Roaming"):
        folder.mkdir(parents=True)
    original = b'model = "offline"\r\n'
    settings = host / "config.toml"
    settings.write_bytes(original)
    (host/"models_cache.json").write_text('{"models":[{"slug":"demo-model","visibility":"list"}]}')
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    assert port != 4199
    (state/"daemon.json").write_text(json.dumps({"port":port,"pid":0}))
    entry = Path(__file__).resolve()
    # The command wrapper uses only ASCII, regardless of the installation path.
    (lab/"fixture.py").write_bytes(entry.read_bytes())
    (lab/"codex.cmd").write_text('@python.exe -I -B -X utf8 "%~dp0fixture.py" --fake %*\n')
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        "SYSTEMROOT","WINDIR","PATHEXT","COMSPEC","TEMP","TMP","SYSTEMDRIVE","OS","LANG"}}
    env.update(SODUS_HOME=str(state), SODUS_WORKSPACE="ui-trial", CODEX_HOME=str(host),
               APPDATA=str(profile/"Roaming"),LOCALAPPDATA=str(profile/"Local"),
               HOME=str(profile), USERPROFILE=str(profile), SODUS_OBSERVE_SYNC="0", SODUS_AUTO_RECOVER="0",
               PYTHONUTF8="1",PATH=os.pathsep.join([
                   str(lab),str(runtime),os.path.join(os.environ["SystemRoot"],"System32")]))
    started = time.monotonic()
    proc = subprocess.Popen([runtime/"pythonw.exe","-I","-B",entry,"--serve",runtime,lab],
        cwd=lab,env=env,stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
    errors=[]
    try:
        while not (lab/"address").is_file() or not (lab/"address").stat().st_size:
            assert proc.poll() is None and time.monotonic()-started<20, "installed window unavailable"
            time.sleep(.1)
        page=browser.new_page(viewport={"width":1090,"height":768}, locale="zh-CN", reduced_motion="reduce")
        page.set_default_timeout(20000)
        page.on("pageerror",lambda e:errors.append(type(e).__name__))
        url=(lab/"address").read_text(encoding="utf8")
        assert url.startswith("http://127.0.0.1:") and "#" in url
        page.goto(url)
        def action(name,root=page):
            root.locator(f'[data-do="{name}"]').first.click()
        def text(value):
            page.get_by_text(value,exact=True).first.wait_for()
        def closed():
            page.locator("dialog").wait_for(state="hidden")
        dlg=page.locator("dialog")
        text("从常用的工具开始")
        assert "#" not in page.url and url.split("#")[1] not in page.content()
        print("Installed window ready in",round(time.monotonic()-started,2),"seconds",flush=True)
        action("connect-0")
        action("confirm")
        text("Codex 已配置")
        assert json.loads((state/"config.json").read_text("utf8"))["automation"]=={"level":1}
        action("start",dlg)
        text("本机服务运行中")
        page.locator("#add").click()
        page.locator("#folder").fill(str(project))
        action("folderPreview")
        action("confirm")
        closed()
        action("record")
        for key,value in [("title","Release check"),("goal","export one report"),("acceptance","keep Chinese")]:
            page.locator("#"+key).fill(value)
        action("saveTask")
        closed()
        task=page.locator("#items").get_by_text("Release check",exact=True)
        task.click()
        action("revise")
        page.locator("#correction").fill("Use EXPORT-9")
        action("saveChange")
        closed()
        task.click()
        text("Use EXPORT-9")
        text("keep Chinese")
        page.keyboard.press("Escape")
        closed()
        page.wait_for_function('document.activeElement.dataset.do === "inspect-0"')
        page.keyboard.press("Control+k")
        assert page.locator('input[type="search"]').evaluate("(node)=>document.activeElement===node")
        action("page-models")
        action("scan")
        text("已检查模型目录")
        page.locator("details.model-source summary").first.click()
        text("demo-model")
        action("chooseScope")
        action("grant-0")
        page.set_viewport_size({"width":375,"height":812})
        page.locator("#included").wait_for()
        assert page.evaluate("document.documentElement.scrollWidth<=document.documentElement.clientWidth")
        action("confirm")
        text("请先确认订阅额度与后台执行范围。")
        page.locator("#included").check()
        action("confirm")
        closed()
        assert json.loads((state/"config.json").read_text("utf8"))["automation"]["level"]==2
        page.set_viewport_size({"width":1090,"height":768})
        action("project-0")
        task.click()
        action("launchPreview")
        text("开始执行")
        receipt=project/"receipt.txt"
        assert not receipt.exists()
        action("confirm")
        closed()
        for _ in range(120):
            if receipt.is_file() and receipt.stat().st_size:break
            page.wait_for_timeout(150)
        assert receipt.read_text("utf8")=="EXPORT-9"
        page.wait_for_timeout(800)
        action("page-tools")
        for _ in range(2):
            action("undo")
            action("confirm")
            closed()
        assert settings.read_bytes()==original and not (state/"config.json").exists()
        page.locator("#theme").click()
        assert not errors, errors
        page.close()
        print("Verified first use, correction, keyboard, grant, single worker delivery and undo")
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)
        # Stop only the isolated daemon and only on the reserved port.
        path=state/"daemon.json"
        if path.is_file():
            owner=json.loads(path.read_text("utf8"))
            if owner.get("pid") and owner["port"]==port:
                subprocess.run([runtime/"python.exe","-I","-B","-m","sodus","down"],
                    env=env,cwd=lab,check=True,timeout=30)


def main():
    from playwright.sync_api import sync_playwright
    parser=argparse.ArgumentParser()
    parser.add_argument("runtime",type=Path)
    opts=parser.parse_args()
    root=opts.runtime.resolve()
    assert (root/"sodus"/"workbench.py").is_file()
    with tempfile.TemporaryDirectory(prefix="sodus-window-") as tmp, sync_playwright() as driver:
        browser=driver.chromium.launch(channel="msedge",headless=True)
        try:
            exercise(Path(tmp),root,browser)
        finally:
            browser.close()


if __name__=="__main__":
    if sys.argv[1:2]==["--fake"]:
        fixture()
    elif sys.argv[1:2]==["--serve"]:
        serve(Path(sys.argv[2]),Path(sys.argv[3]))
    else:
        main()
