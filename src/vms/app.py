import os
import tempfile

os.environ["MPLCONFIGDIR"] = tempfile.mkdtemp()
os.environ["RAY_DISABLE_FAILURE_SIGNAL_HANDLER"] = "1"

import json
import os
from collections import Counter
from datetime import datetime, timezone
from io import BytesIO
from os import environ
from pathlib import Path
from uuid import uuid4

import holoviews as hv
import matplotlib
import pandas as pd
import sentry_sdk
from apitofsim.api import ureg
from apitofsim.plotting.spectrogram import basic_spectrogram, get_intensities
from apitofsim.transmission import TRANSMISSION_MODELS
from apitofsim.workflow import DatabasePaths
from duckdb import ColumnExpression, ConstantExpression
from lxml import etree
from pint import set_application_registry
from starlette.applications import Starlette
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette_wtf import CSRFProtectMiddleware, csrf_protect, csrf_token
from wtforms.fields.choices import SelectChoice

from .cluster_info import (
    cluster_display,
    cluster_displays,
    detail_structures,
    display_text,
)
from .configuration import recorded_settings
from .db import DatabaseMiddleware, get_connection, open_result_db
from .forms import (
    INSTRUMENT_FORMS,
    SettingsForm,
    instrument_form_class,
    settings_errors,
)
from .jobs import get_status_dict, update_analysis
from .monitoring import init_sentry
from .resources import bokeh_application, lifespan, templates
from .settings import database_path, job_result_path, submitted_settings_path

matplotlib.use("SVG")
hv.extension("matplotlib")  # type: ignore

set_application_registry(ureg)
status = get_status_dict()


def render_template(request, path, **context):
    return templates.TemplateResponse(request, path, context)


def selectable_clusters():
    db = get_connection()
    rows = db.db.execute(
        "SELECT c.id, p.pathway_count "
        "FROM cluster c JOIN (SELECT cluster_id, count(*) AS pathway_count "
        "FROM pathway GROUP BY cluster_id) p ON c.id = p.cluster_id"
    ).fetchall()
    displays = cluster_displays(
        db.db,
        [row[0] for row in rows],
        separate_sources=True,
    )
    for id, pathway_count in rows:
        display = displays[id]
        display["pathway_count"] = pathway_count
        display["molecule_count"] = sum(
            part["count"] for part in display["constituents"]
        )
    return displays


@csrf_protect
async def settings(request):
    from time import time

    source = request.query_params.get("from_job") if request.method == "GET" else None
    if source is not None:
        try:
            job = configuration_job(request, source)
        except FileNotFoundError:
            return redirect_to_jobs(request)
        saved = load_submitted_settings(job)
        if saved is None:
            return RedirectResponse(
                f"/analysis?jobid={source}#configuration", status_code=303
            )
        form = SettingsForm(request, formdata=FormData(saved))
    else:
        form = await SettingsForm.from_formdata(request)
    if await form.validate_on_submit():
        arguments = form.get_data()
        job_id = uuid4()
        result_db_path = job_result_path(job_id.hex)
        display = selectable_clusters()[int(form.cluster.data)]
        status[job_id.hex] = {  # type: ignore
            "status": "pending",
            "owner": request.session.setdefault("job_owner", uuid4().hex),
            "cluster_label": display["text"],
            "cluster_display": display,
            "submitted_at": datetime.now(timezone.utc).isoformat(),
            "counts": {"requested": int(arguments["config"]["N"]), "completed": 0},
            "arguments": arguments,
            "submitted_settings": form.submitted_settings(),
            "result_db_path": str(result_db_path),
            "last_update": {},
            "start_time": time(),
            "trace_headers": (
                dict(sentry_sdk.get_current_scope().iter_trace_propagation_headers())
                if sentry_sdk.get_client().is_active()
                else {}
            ),
        }
        await request.app.state.job_sender.send((job_id.hex, status[job_id.hex]))
        return RedirectResponse(f"/analysis?jobid={job_id.hex}#queue", status_code=303)
    context = {"primary_cluster": None}
    if (
        (request.method == "POST" or source is not None)
        and not form.cluster.errors
        and form.cluster.data not in (None, "None", "")
    ):
        context = pathways_context(form, int(form.cluster.data), submitted=True)
    form_errors, field_errors = settings_errors(form)
    cluster_options = selectable_clusters()
    form.cluster.choices = [
        SelectChoice(
            value, display_text(cluster_options[int(value)]) if value else label, attrs
        )
        for value, label, _, attrs in form.cluster.iter_choices()
    ]
    molecules = {
        part["text"]: part
        for option in cluster_options.values()
        for part in option["constituents"]
    }
    return render_template(
        request,
        "settings/settings.html",
        form=form,
        form_errors=form_errors,
        field_errors=field_errors,
        cluster_options=cluster_options,
        molecule_filters=sorted(
            molecules.values(), key=lambda part: (part["common_name"], part["text"])
        ),
        **context,
    )


def hypothetical_spectrogram(cluster_ids, masses, max_mass=None):
    if max_mass is None:
        max_mass = (
            get_connection()
            .db.sql("SELECT max(atomic_mass) FROM cluster WHERE charge <> 0")
            .fetchone()[0]
        )
    spectrogram = hv.Spikes(
        (masses, 1),
        hv.Dimension("m/z", soft_range=(0, max_mass)),
        "Intensity",
    )
    return spectrogram_svg(spectrogram, cluster_ids, hypothetical=True)


def spectrogram_svg(spectrogram, cluster_ids, *, hypothetical=False):
    matplotlib_fig = hv.render(spectrogram.opts(fig_inches=(6, 3), aspect=2))
    ax = matplotlib_fig.axes[0]
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    if hypothetical:
        ax.set_yticks([])
    f = BytesIO()
    matplotlib_fig.savefig(f, format="svg")
    f.seek(0)
    ns = {"svg": "http://www.w3.org/2000/svg"}
    tree = etree.parse(f)
    lines = tree.getroot().xpath(
        "//svg:g[@id='LineCollection_1']/svg:path", namespaces=ns
    )
    for line, cluster_id in zip(lines, cluster_ids, strict=True):
        line.attrib["id"] = "spectrogram-line-cluster-" + str(cluster_id)
        line.attrib["__AT_SYMBOL__click"] = f"current_cluster = {cluster_id}"
        line.attrib["__AT_SYMBOL__mouseover"] = f"active_cluster = {cluster_id}"
        line.attrib["__AT_SYMBOL__mouseout"] = "active_cluster = null"
        line.attrib["__COLON__style"] = (
            f"(active_cluster || current_cluster) == {cluster_id} ? {{'stroke': 'var(--color-blue-700)', 'z-index': 1}} : {{}}"
        )
    if lines:
        # Draw the current cluster on top of the others
        lines[-1].addnext(
            etree.XML(
                """
                <g style="pointer-events: none;">
                    <use __COLON__href="'#spectrogram-line-cluster-' + (active_cluster || current_cluster)"/>
                </g>
                """
            )
        )
    return (
        etree.tostring(tree, encoding="unicode")
        .replace("__AT_SYMBOL__", "@")
        .replace("__COLON__", ":")
    )


async def pathways_fragment(request):
    form = await SettingsForm.from_formdata(request)
    if "cluster" not in request.query_params:
        raise HTTPException(400, detail="Missing cluster parameter")
    if not request.query_params["cluster"]:
        return render_template(
            request, "settings/_render_pathways.html", primary_cluster=None
        )

    try:
        cluster_id = int(request.query_params["cluster"])
    except ValueError:
        raise HTTPException(400, detail="Invalid cluster parameter") from None
    return render_template(
        request, "settings/_render_pathways.html", **pathways_context(form, cluster_id)
    )


async def cluster_source_fragment(request):
    row = (
        get_connection()
        .db.execute(
            "SELECT c.common_name, c.import_info, a.variant FROM cluster c "
            "LEFT JOIN cluster_annotation a ON c.id=a.cluster_id WHERE c.id = ?",
            [request.path_params["cluster_id"]],
        )
        .fetchone()
    )
    if row is None:
        raise HTTPException(404)
    name, raw_info, variant = row
    info = json.loads(raw_info) if raw_info else {}
    metadata = info.get("import_metadata") or {}
    outputs = [
        (source, data["src"])
        for source, data in (info.get("sources") or {}).items()
        if data.get("src")
    ]
    return render_template(
        request,
        "settings/_cluster_source.html",
        name=metadata.get("name") or name,
        metadata=metadata,
        variant=json.loads(variant or "{}"),
        provenance=info.get("provenance") or {},
        outputs=outputs,
    )


def cluster_structure_fragment(request):
    db = get_connection()
    cluster_id = request.path_params["cluster_id"]
    declared = cluster_displays(db.db, [cluster_id]).get(cluster_id)
    if declared is None:
        raise HTTPException(404)
    views, blocks = detail_structures(db, cluster_id)
    raw = None
    if not views and db.ase_db is not None:
        ase_id = db.db.execute(
            "select ase_mol_id from cluster where id=?", [cluster_id]
        ).fetchone()[0]
        if ase_id is not None:
            from io import StringIO

            from ase.io import write

            xyz = StringIO()
            write(xyz, db.ase_db.get(ase_id).toatoms(), format="xyz")
            raw = xyz.getvalue()
    return render_template(
        request,
        "settings/_cluster_structures.html",
        cluster_id=cluster_id,
        views=views,
        blocks=blocks,
        declared=declared,
        raw=raw,
        modes={
            basis: (["3D"] if blocks[basis] else []) + list(view["pictures"])
            for basis, view in views.items()
        },
    )


def pathway_data(cluster_id, *, details=True, selected=None):
    db = get_connection()
    cluster_df = (
        db.clusters_query(parent=cluster_id)
        .select(
            "* EXCLUDE (import_info), "
            "json_extract_string(import_info, '$.import_metadata.name') AS source_name"
        )
        .fetchdf()
        .replace({pd.NA: None})
    )
    pathways_relations = db.pathways_query(parent=cluster_id).fetchdf()
    if selected is not None:
        pathways_relations = pathways_relations[pathways_relations["id"].isin(selected)]
        included = {
            cluster_id,
            *pathways_relations["product1_id"],
            *pathways_relations["product2_id"],
        }
        cluster_df = cluster_df[cluster_df["id"].isin(included)]
    clusters = {}
    labels = cluster_displays(db.db, cluster_df["id"].tolist())
    for cluster in cluster_df.itertuples():
        cluster = cluster._asdict()
        cluster["display"] = labels[cluster["id"]]
        if details and db.ase_db is not None and cluster.get("ase_mol_id") is not None:
            atoms = db.ase_db.get(int(cluster["ase_mol_id"])).toatoms()
            cluster.update(
                formula=atoms.get_chemical_formula(), symbols=str(atoms.symbols)
            )
        clusters[cluster["id"]] = cluster
    pathways = []
    for pathway in pathways_relations.itertuples():
        cluster = clusters[pathway.cluster_id]
        product1 = clusters[pathway.product1_id]
        product2 = clusters[pathway.product2_id]
        bonding_energy = (
            product1["electronic_energy"]
            + product2["electronic_energy"]
            - cluster["electronic_energy"]
        )

        pathways.append(
            {
                "cluster": (pathway.cluster_id, cluster["common_name"]),
                "product1": (pathway.product1_id, product1["common_name"]),
                "product2": (pathway.product2_id, product2["common_name"]),
                "bonding_energy": bonding_energy,
                "id": pathway.id,
            }
        )

    return clusters, pathways


def pathways_context(form, cluster_id, *, submitted=False, details=True):
    clusters, candidates = pathway_data(cluster_id, details=details)
    pathways = []
    submitted_entries = (
        {entry.form.pathway.data: entry.form for entry in form.pathways}
        if submitted
        else {}
    )
    if not submitted:
        # FieldList's placeholder is not a real pathway and must not be submitted.
        while form.pathways.entries:
            form.pathways.pop_entry()
    for pathway in candidates:
        pathway_id = pathway["id"]
        entry = (
            submitted_entries.get(pathway_id)
            if submitted
            else form.pathways.append_entry({"pathway": pathway_id}).form
        )
        if entry is None:
            continue
        pathway["form"] = entry
        pathways.append(pathway)

    groups = group_pathways(pathways, clusters, submitted=submitted)
    plotted_clusters = {cluster_id}
    for pathway in pathways:
        if pathway["form"].enabled.data:
            plotted_clusters.update((pathway["product1"][0], pathway["product2"][0]))
    charged = [
        cluster
        for id, cluster in clusters.items()
        if id in plotted_clusters and cluster["charge"]
    ]
    return dict(
        **pathway_panel(cluster_id, clusters, pathways),
        pathway_groups=groups,
        mass_spectrogram=(
            hypothetical_spectrogram(
                [c["id"] for c in charged], [c["atomic_mass"] for c in charged]
            )
            if details
            else None
        ),
    )


def pathway_panel(cluster_id, clusters, pathways):
    return dict(
        primary_cluster=(cluster_id, clusters[cluster_id]["common_name"]),
        clusters=clusters.values(),
        cluster_labels={id: cluster["display"] for id, cluster in clusters.items()},
        pathways=pathways,
    )


def group_pathways(pathways, clusters, *, submitted):
    def composition(cluster_id):
        parts = clusters[cluster_id]["display"]["constituents"]
        if not parts or any(not part["common_name"] for part in parts):
            return (("record", cluster_id),)
        return tuple(
            sorted(
                (part["formula"], part["charge"], part["common_name"], part["count"])
                for part in parts
            )
        )

    groups = {}
    for pathway in pathways:
        products = (pathway["product1"][0], pathway["product2"][0])
        key = tuple(sorted(composition(id) for id in products))
        groups.setdefault(key, []).append(pathway)

    result = []
    for variants in groups.values():
        first_composition = composition(variants[0]["product1"][0])
        for variant in variants:
            products = (variant["product1"], variant["product2"])
            variant["products"] = (
                products
                if composition(products[0][0]) == first_composition
                else products[::-1]
            )
        variants.sort(
            key=lambda variant: (
                sum(
                    bool(clusters[id]["display"]["variant"])
                    for id, _ in variant["products"]
                ),
                variant["id"],
            )
        )
        for variant in variants:
            variant["product_choices"] = [
                product_choices(variant, variants, clusters, index) for index in (0, 1)
            ]
        enabled = [variant for variant in variants if variant["form"].enabled.data]
        selected = next(
            (
                variant
                for variant in variants
                if variant["form"].variant_selected.data == "true"
            ),
            enabled[0] if enabled else variants[0],
        )
        if not submitted:
            enabled = [selected]
            for variant in variants:
                variant["form"].enabled.data = variant is selected
        result.append(
            {"variants": variants, "selected": selected["id"], "enabled": len(enabled)}
        )
    return result


def product_choices(variant, variants, clusters, index):
    """Offer product variants that preserve the other product."""
    companion = variant["products"][1 - index]
    product = variant["products"][index][0]
    choices = {product: variant["id"]}
    for candidate in variants:
        if candidate["products"][1 - index] == companion:
            choices.setdefault(candidate["products"][index][0], candidate["id"])
    if len(choices) < 2:
        return []
    labels = {id: clusters[id]["display"]["variant"] or "Standard" for id in choices}
    counts = Counter(labels.values())
    return [
        {
            "product": id,
            "pathway": choices[id],
            "label": labels[id]
            if counts[labels[id]] == 1
            else f"{labels[id]} · Record {id}",
        }
        for id in sorted(
            choices, key=lambda id: (labels[id] != "Standard", labels[id], id)
        )
    ]


async def hypothetical_spectrogram_fragment(request):
    form = SettingsForm(request, formdata=request.query_params)
    if not form.pathways.validate(form) or not form.cluster.validate(form):
        raise HTTPException(400, detail="Invalid pathways data")
    cluster_id = int(form.cluster.data)
    pathway_ids = [
        pathway["pathway"] for pathway in form.pathways.data if pathway["enabled"]
    ]
    cluster_infos = (
        get_connection()
        .db.execute(
            "SELECT id, atomic_mass FROM cluster WHERE charge <> 0 AND id IN ("
            "SELECT ? UNION SELECT unnest([product1_id, product2_id]) "
            "FROM pathway WHERE cluster_id = ? AND id = ANY(?)) ORDER BY id",
            [cluster_id, cluster_id, pathway_ids],
        )
        .fetchnumpy()
    )
    return HTMLResponse(
        hypothetical_spectrogram(cluster_infos["id"], cluster_infos["atomic_mass"])
    )


async def instrument_fragment(request):
    model = request.query_params.get("instrument_model")
    if model not in INSTRUMENT_FORMS:
        raise HTTPException(400, detail="Invalid instrument parameter")
    return render_template(
        request,
        "settings/_render_instrument.html",
        form=instrument_form_class(model)(prefix="instrument-"),
    )


@csrf_protect
async def cancel_analysis(request):
    from .jobs import process_jobid
    from .jobs.queue import request_cancellation

    jobid = process_jobid(request)
    info = status[jobid]
    if info.get("owner") is None or info["owner"] != request.session.get("job_owner"):
        raise HTTPException(403)
    request_cancellation(info)
    return RedirectResponse(f"/analysis?jobid={jobid}", status_code=303)


async def jobs(request):
    from .jobs.failures import result_db_missing, result_sidecar_missing

    owner = request.session.get("job_owner")
    entries = [
        {
            **info,
            "jobid": jobid,
            "cluster_display": job_cluster_label(info),
            "sidecar_missing": result_sidecar_missing(info),
            "result_missing": result_db_missing(info),
        }
        for jobid, info in status.items()
        if owner is not None
        and info.get("owner") == owner
        and info["status"] != "cancelled"
    ]
    entries.sort(key=lambda info: info["start_time"], reverse=True)
    return render_template(
        request,
        "jobs/list.html" if request.url.path.endswith("/list") else "jobs/jobs.html",
        jobs=entries,
        active=any(info["status"] in ("pending", "running") for info in entries),
    )


def redirect_to_jobs(request):
    if request.headers.get("HX-Request") == "true":
        return HTMLResponse("", headers={"HX-Redirect": "/jobs"})
    return RedirectResponse("/jobs", status_code=303)


async def analysis(request):
    from vms.jobs.cancellation import cancelled_statuses
    from vms.jobs.failures import failure_statuses, result_db_missing

    from .jobs import process_jobid

    jobid = process_jobid(request)
    info = status[jobid]
    if result_db_missing(info):
        return redirect_to_jobs(request)
    completed = "result" in info
    can_cancel = info.get("owner") is not None and info.get(
        "owner"
    ) == request.session.get("job_owner")
    failure = info.get("failure")
    return render_template(
        request,
        "analysis/analysis.html",
        jobid=jobid,
        info=info,
        cluster_label=job_cluster_label(info),
        can_cancel=can_cancel,
        cancel_token=csrf_token(request) if can_cancel else None,
        completed=completed,
        failure=failure,
        job_status=info["status"],
        statuses=(
            failure_statuses(failure)
            if failure
            else cancelled_statuses(info)
            if "cancelled_stage" in info
            else {"queue": "done", "skimmer": "done", "apitof": "done"}
            if completed
            else {"queue": "processing", "skimmer": "pending", "apitof": "pending"}
        ),
        infos={
            "queue": "Queuing",
            "skimmer": "",
            "densityandr": "",
            "apitof": "",
        },
        queue=None,
        jobs_ahead=info.get("jobs_ahead"),
        survived=0,
        fragmented=0,
        realizations=0,
        iterations=0,
        ratio=0,
    )


def result_job(jobid):
    info = status.get(jobid)
    if info is None or "result" not in info:
        raise HTTPException(404)
    DatabasePaths(info["result_db_path"]).require_database()
    return info


def job_cluster_label(job):
    if display := job.get("cluster_display"):
        return display
    if label := job.get("cluster_label"):
        return cluster_display(label)
    cluster_id = job.get("result", {}).get("cluster") or job.get("failure", {}).get(
        "cluster_id"
    )
    if cluster_id is not None:
        db = get_connection()
        cluster = (
            db.clusters_query()
            .filter(ColumnExpression("id") == ConstantExpression(cluster_id))
            .select("id")
            .fetchone()
        )
        if cluster:
            return cluster_displays(db.db, [cluster_id])[cluster_id]
        return f"Cluster {cluster_id}"
    return None


def configuration_job(request, jobid):
    from .jobs import process_jobid

    return result_job(process_jobid(request, jobid=jobid))


def load_submitted_settings(job):
    if "submitted_settings" in job:
        return job["submitted_settings"]
    try:
        return json.loads(
            submitted_settings_path(job["result_db_path"]).read_text(encoding="utf-8")
        )
    except FileNotFoundError:
        return None


def result_configuration(db):
    configs = list(db.iter_configs())
    if len(configs) != 1:
        raise HTTPException(
            500, detail="Result database has unexpected number of configs"
        )
    return configs[0].config


async def configuration(request):
    jobid = request.path_params["jobid"]
    try:
        job = configuration_job(request, jobid)
        saved = load_submitted_settings(job)
        context = {"pathways": (), "histogram": None}
        if saved is not None:
            form = SettingsForm(request, formdata=FormData(saved))
            context = pathways_context(
                form, int(form.cluster.data), submitted=True, details=False
            )
        else:
            with open_result_db(database_path, job["result_db_path"]) as db:
                config = result_configuration(db)
            form = SettingsForm(request, data=recorded_settings(config))
            context["histogram"] = {
                "Bin width": config["bin_width"],
                "Density histogram maximum energy": config["energy_max"],
                "Rate histogram maximum energy": config["energy_max_rate"],
            }
    except FileNotFoundError:
        return redirect_to_jobs(request)
    return render_template(
        request,
        "analysis/configuration.html",
        jobid=jobid,
        form=form,
        cluster_label=job_cluster_label(job),
        can_prefill=saved is not None,
        **context,
    )


def prepare_plot(request, plot, jobid, result, **kwargs):
    from bokeh.embed import server_document

    plot_url = str(request.url_for("bokeh", path=f"/{plot}"))
    return server_document(plot_url, arguments={"jobid": jobid, **result, **kwargs})


async def explorer_plot(request):
    jobid = request.path_params["jobid"]
    try:
        job = result_job(jobid)
    except FileNotFoundError:
        return redirect_to_jobs(request)
    plot_script = prepare_plot(request, "explorer", jobid, job["result"])
    return render_template(
        request,
        "analysis/plot.html",
        plot="explorer",
        plot_script=plot_script,
    )


async def transmission(request):
    jobid = request.path_params["jobid"]
    model = request.path_params["model"]
    try:
        job = result_job(jobid)
    except FileNotFoundError:
        return redirect_to_jobs(request)
    plot_script = prepare_plot(
        request, "spectrogram", jobid, job["result"], transmission_model=model
    )
    return render_template(
        request,
        "analysis/transmission.html",
        model=model,
        jobid=jobid,
        plot_script=plot_script,
    )


async def transmissioncalc(request):
    from apitofsim.transmission import transform_intensity

    jobid = request.path_params.get("jobid")
    model = request.path_params.get("model")

    if jobid is None or model is None:
        raise HTTPException(404)
    try:
        job = result_job(jobid)
        result = job["result"]
        with open_result_db(database_path, job["result_db_path"]) as db:
            df = get_intensities(
                db,
                experiment_id=result["experiment"],
                cluster_id=result["cluster"],
                is_single_pathway=False,
                include_product_id=True,
            )
    except FileNotFoundError:
        return redirect_to_jobs(request)
    transform_intensity(df, model)
    counts = {
        "input_clusters": None,
        "output_clusters_total": None,
        "output_clusters": [None] * len(df),
    }
    intensities = df["intensity"].to_numpy()
    total_intensity = intensities.sum()
    if request.query_params.get("input_clusters"):
        counts["input_clusters"] = float(request.query_params["input_clusters"])
    if request.query_params.get("output_clusters_total"):
        counts["output_clusters_total"] = float(
            request.query_params["output_clusters_total"]
        )

    if counts["input_clusters"] is not None:
        counts["output_clusters_total"] = counts["input_clusters"] * total_intensity
    elif counts["output_clusters_total"] is not None and total_intensity:
        counts["input_clusters"] = counts["output_clusters_total"] / total_intensity

    clusters = []
    db = get_connection()
    ids = df.loc[df["intensity"] != 0, "product_id"].unique().tolist()
    labels = cluster_displays(db.db, ids)
    for _, row in df.iterrows():
        if row["intensity"] == 0:
            continue
        clusters.append(
            {
                "cluster": labels.get(row["product_id"], row["product_name"]),
                "mass": row["atomic_mass"],
                "count": (
                    counts["input_clusters"] * row["intensity"]
                    if counts["input_clusters"] is not None
                    else None
                ),
            }
        )

    return render_template(
        request,
        "analysis/transmissioncalc.html",
        counts=counts,
        clusters=clusters,
        jobid=jobid,
        model=model,
    )


def pathway_results(db, result):
    cluster_id = result["cluster"]
    experiment = result["experiment"]
    rows = db.db.execute(
        """
        SELECT r.n_escaped_total, f.pathway_id, f.count
        FROM multi_pathway_experiment_result r
        LEFT JOIN pathway_fragmentation f ON f.experiment_result_id = r.id
        WHERE r.experiment_run_id = ? AND r.cluster_id = ?
        """,
        [experiment, cluster_id],
    ).fetchall()
    if not rows:
        raise HTTPException(404)
    survived = rows[0][0]
    counts = {id: count for _, id, count in rows if id is not None}
    clusters, pathways = pathway_data(cluster_id, selected=counts)
    for pathway in pathways:
        pathway["products"] = (pathway["product1"], pathway["product2"])
        pathway["count"] = counts[pathway["id"]]

    spectrum = get_intensities(
        db,
        experiment_id=experiment,
        cluster_id=cluster_id,
        is_single_pathway=False,
        include_product_id=True,
    )
    spectrum = spectrum[
        spectrum["product_id"].isin(id for id, c in clusters.items() if c["charge"])
    ]
    return dict(
        **pathway_panel(cluster_id, clusters, pathways),
        survived=survived,
        total=survived + sum(counts.values()),
        mass_spectrogram=spectrogram_svg(
            basic_spectrogram(spectrum), spectrum["product_id"]
        ),
    )


async def results_pathways(request):
    try:
        job = result_job(request.path_params["jobid"])
        with open_result_db(database_path, job["result_db_path"]) as db:
            context = pathway_results(db, job["result"])
    except FileNotFoundError:
        return redirect_to_jobs(request)
    return render_template(
        request, "settings/_render_pathways.html", readonly=True, **context
    )


async def spectrogram_plot(request):
    jobid = request.path_params["jobid"]
    try:
        job = result_job(jobid)
        result = job["result"]
        with open_result_db(database_path, job["result_db_path"]) as db:
            voltages = result_configuration(db)["voltages"]
            cluster_charge = (
                db.experiment_clusters_query(result["experiment"], result["cluster"])
                .select("cluster_charge")
                .fetchone()[0]
            )
    except FileNotFoundError:
        return redirect_to_jobs(request)
    plot_script = prepare_plot(request, "spectrogram", jobid, result)
    return render_template(
        request,
        "analysis/spectrogram.html",
        jobid=jobid,
        cluster_label=job_cluster_label(job),
        plot_script=plot_script,
        transmission_models=TRANSMISSION_MODELS,
        cluster_charge=cluster_charge,
        voltages=voltages,
    )


init_sentry("starlette")
app = Starlette(
    routes=[
        Route("/", settings, methods=["GET", "POST"]),
        Route("/fragments/pathways", pathways_fragment),
        Route(
            "/fragments/cluster-structure/{cluster_id:int}", cluster_structure_fragment
        ),
        Route("/fragments/cluster-source/{cluster_id:int}", cluster_source_fragment),
        Route("/fragments/hypothetical-spectrogram", hypothetical_spectrogram_fragment),
        Route("/fragments/instrument", instrument_fragment),
        Route("/jobs", jobs),
        Route("/jobs/list", jobs),
        Route("/analysis", analysis),
        Route("/analysis/cancel", cancel_analysis, methods=["POST"]),
        Route("/analysis/updates", update_analysis),
        Route("/analysis/results/{jobid}/pathways", results_pathways),
        Route("/analysis/results/{jobid}/explorer", explorer_plot, name="explorer"),
        Route(
            "/analysis/results/{jobid}/configuration",
            configuration,
            name="configuration",
        ),
        Route(
            "/analysis/results/{jobid}/spectrogram",
            spectrogram_plot,
            name="spectrogram",
        ),
        Route(
            "/analysis/results/{jobid}/transmission/{model}",
            transmission,
            name="transmission",
        ),
        Route(
            "/analysis/results/{jobid}/transmission/{model}/calc",
            transmissioncalc,
            name="transmissioncalc",
        ),
        Mount(
            "/viewer-components",
            StaticFiles(packages=[("apitofresview", "static/components")]),
            name="viewer-components",
        ),
        Mount("/analysis/bokeh", bokeh_application, name="bokeh"),
        Mount(
            "/static",
            StaticFiles(directory=Path(__file__).parent / "static"),
            name="static",
        ),
    ],
    middleware=[
        Middleware(
            SessionMiddleware, secret_key=environ.get("SECRET_KEY", "a-secret-key")
        ),
        Middleware(
            CSRFProtectMiddleware, csrf_secret=environ.get("SECRET_KEY", "a-secret-key")
        ),
        Middleware(DatabaseMiddleware),
    ],
    lifespan=lifespan,
)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app)
