"""Serve resultviewer Bokeh plots from completed simulation databases."""

from apitofresview.webapp import explorer_bokeh
from bokeh.models import Div
from bokeh.server.asgi import BokehASGI

from vms.db import open_result_db


def make_bokeh_app(cluster_path):
    from vms.jobs import get_status_dict

    jobs = get_status_dict()

    def database_for(doc):
        args = doc.session_context.request.arguments
        values = args.get("jobid", [])
        if len(values) != 1:
            raise ValueError("Missing job ID")
        jobid = values[0].decode()
        job = jobs.get(jobid)
        if job is None or "result" not in job:
            raise ValueError("Results are not available")
        for name, value in job["result"].items():
            if args.get(name) != [str(value).encode()]:
                raise ValueError("Invalid plot selection")
        return open_result_db(cluster_path, job["result_db_path"])

    def explorer(doc):
        try:
            db = database_for(doc)
            try:
                explorer_bokeh(db, doc, structure_names=True, layout="contained")
            except Exception:
                db.close()
                raise
        except FileNotFoundError:
            doc.clear()
            doc.add_root(
                Div(
                    text="The result was deleted to make room for other results. "
                    '<a href="/jobs" target="_top">Return to the list of experiments</a>'
                )
            )
            return
        doc.on_session_destroyed(lambda session_context: db.close())

    return BokehASGI({"/explorer": explorer})
