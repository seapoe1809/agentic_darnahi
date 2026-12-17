"""Keep the durable analysis worker in the app service's lifetime."""
import os
import signal
from threading import Thread
from time import sleep


def post_worker_init(worker):
    from darna import app, apple_health_worker, run_analysis_job

    def stop_server():
        if os.getppid() == worker.ppid:
            os.kill(worker.ppid, signal.SIGTERM)

    app.extensions['darnahi_stop'] = stop_server

    def run():
        while True:
            try:
                with app.app_context():
                    did_work = run_analysis_job()
            except Exception as error:
                worker.log.error('Analysis worker failed (%s)', type(error).__name__)
                did_work = False
            if not did_work:
                sleep(2)

    Thread(target=run, name='record-analysis', daemon=True).start()
    apple_health_worker()
