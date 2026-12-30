"""Job persistence for the Jobs tab."""

import os
import stat
import time

from job_store import JobStore

import api


def test_job_store_roundtrip_and_mode(tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    store.save(
        [
            {
                "job_id": "job-1",
                "email": "user@example.com",
                "status": "failed",
                "error": "timeout",
                "source": "auto_relogin",
                "created_at": time.time(),
            }
        ]
    )
    loaded = store.load()
    assert loaded[0]["job_id"] == "job-1"
    assert loaded[0]["source"] == "auto_relogin"
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600


def test_restore_jobs_keeps_finished_and_fails_interrupted(monkeypatch, tmp_path):
    store = JobStore(tmp_path / "jobs.json")
    now = time.time()
    store.save(
        [
            {
                "job_id": "done-1",
                "email": "ok@example.com",
                "status": "done",
                "token": "tok",
                "created_at": now,
                "finished_at": now,
            },
            {
                "job_id": "run-1",
                "email": "run@example.com",
                "status": "running",
                "created_at": now,
            },
        ]
    )
    monkeypatch.setattr(api, "JOB_STORE", store)
    api._jobs.clear()
    api._restore_jobs()

    assert api._jobs["done-1"].status == api.JobStatus.DONE
    assert api._jobs["done-1"].token == "tok"
    assert api._jobs["run-1"].status == api.JobStatus.FAILED
    assert "restart" in (api._jobs["run-1"].error or "")
    api._jobs.clear()
