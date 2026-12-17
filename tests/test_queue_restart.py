"""An old worker can outlive its daemon. Waiting tasks must not enter its directory."""
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap


def test_restart_after_owner_exit_rechecks_living_worker(tmp_path):
    worker = tmp_path/"child.py"
    worker.write_text(textwrap.dedent("""
        from pathlib import Path
        import os,sys,time,json
        sys.stdin.read()
        path=Path("launches")
        with path.open("a") as f:
            f.write(str(os.getpid())+"\\n")
        if not Path("release").exists():
            Path("started").write_text(str(time.monotonic()))
            deadline = time.monotonic()+35
            while not Path("release").exists() and time.monotonic()<deadline:
                time.sleep(.03)
            assert Path("release").exists(), "parent failed to release writer before test deadline"
            Path("old-result").write_text("kept")
        else:
            assert Path("old-result").read_text()=="kept"
            print(json.dumps({"type":"result","result":"resumed"}))
    """),encoding="utf8")
    env={k:v for k,v in os.environ.items() if k.upper() in
         ("PATH","PATHEXT","COMSPEC","WINDIR","SYSTEMROOT","TEMP","TMP","OS","SYSTEMDRIVE","PROGRAMFILES")}
    env.update(USERPROFILE=str(tmp_path),HOME=str(tmp_path),SODUS_HOME=str(tmp_path/"state"),
               SODUS_WORKSPACE="restart-test",SODUS_AUTO_RECOVER="0",SODUS_OBSERVE_SYNC="0",
               SODUS_WATCHDOG="1", SODUS_WATCHDOG_INTERVAL="1")
    setup=textwrap.dedent("""
        import json,os,sys,time,threading
        from pathlib import Path
        from sodus import agents,providers,config,routes,runner,db,server
        base=Path.cwd()
        work=base/"sample"
        assert config.HOME == base/"state"
        config.ensure_dirs()
        def trace(step):
            with (base/"stages").open("a") as f:
                print(step,round(time.monotonic(),2),file=f)
        trace("owner_entered")
        agents.SPECS["stub"]=agents.AgentSpec("stub","claude",
            (sys.executable,str(base/"child.py")),(providers.ANTHROPIC,))
        def until(fn, seconds=14):
            deadline=time.monotonic()+seconds
            while time.monotonic()<deadline:
                if fn():return
                time.sleep(.05)
            raise AssertionError("deadline exceeded")
    """)
    def run(snippet):
        # The owner intentionally exits with a live child. A pipe inherited by a
        # descendant would make communicate() wait for EOF until that child exits.
        log = tmp_path / "owner.log"
        with log.open("wb") as output:
            done = subprocess.run([sys.executable,"-B","-X","utf8","-c",setup+textwrap.dedent(snippet)],
                                  cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, stdout=output,
                                  stderr=subprocess.STDOUT, timeout=40)
        if done.returncode:
            timeline = (tmp_path/"stages").read_text()
            start = tmp_path/"sample"/"started"
            raise AssertionError(f"worker start {start.read_text() if start.exists() else None}\\n{timeline}\\n"
                                 + log.read_text(encoding="utf8", errors="replace")[-1400:])
    try:
        run("""
            work.mkdir()
            config.config_path().write_text(json.dumps({"concurrency":{"total":1},"memory":{"dream_daily_tokens":0}}))
            providers.upsert(providers.Provider("stub-local",providers.ANTHROPIC))
            routes.upsert(routes.Route("stub","stub",("stub-local",)))
            tid=db.create_task("test")["id"]
            a=runner.RUNNER.start(tid,"stub",cwd=str(work),verify_run=False)["id"]
            until(lambda:(work/"launches").exists())
            trace("first_launched")
            b=runner.RUNNER.start(tid,"stub",cwd=str(work),queue=True,verify_run=False)["id"]
            (base/"ids.json").write_text(json.dumps([a,b]))
            trace("second_queued")
            os._exit(0)
        """)
        run("""
            a,b=json.loads((base/"ids.json").read_text())
            trace("before_server")
            with server._QuietServer(("127.0.0.1",0),server.Handler) as http:
                trace("restart_bound")
                th=threading.Thread(target=server._serve_bound,args=(http,http.server_port,"127.0.0.1"),daemon=True)
                th.start()
                from sodus import daemon
                until(lambda:daemon.health(http.server_port))
                trace("restart_healthy")
                assert db.write_holder(work)["run_id"]==a, (db.get_run(a)["status"],db.get_run(b)["status"])
                assert db.get_run(b)["status"]=="queued"
                assert len((work/"launches").read_text().splitlines())==1
                (work/"release").touch()
                until(lambda:db.get_run(b)["status"]=="completed")
                assert db.get_run(a)["status"]=="failed"
                assert not db.write_holder(work)
                assert (work/"old-result").read_text()=="kept"
                assert len((work/"launches").read_text().splitlines())==2
                assert db.count_runs()==2
                http.shutdown()
                th.join(4)
        """)
    finally:
        if (tmp_path/"sample").is_dir():
            (tmp_path/"sample/release").touch()
