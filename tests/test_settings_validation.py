import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

import duckdb
import pytest
from apitofsim.transmission import VOLTAGES_NEGATIVE, VOLTAGES_POSITIVE
from apitofsim.workflow.db import ClusterDatabase
from playwright.sync_api import expect
from starlette.applications import Starlette
from starlette.datastructures import FormData
from starlette.requests import Request
from starlette.routing import Route
from starlette.testclient import TestClient
from wtforms import FormField, SelectField

from vms.app import (
    app,
    cluster_source_fragment,
    instrument_fragment,
    pathway_results,
    pathways_context,
    templates,
)
from vms.cluster_info import cluster_display
from vms.db import current_db
from vms.forms import (
    SettingsForm,
    SimulationForm,
    get_cluster_choices,
    settings_errors,
)

STATIC_JS = Path(__file__).resolve().parents[1] / "src/vms/static/index.js"
STATIC_CSS = STATIC_JS.with_suffix(".css")


class ExampleSimulationForm(SimulationForm):
    histogram_precision = SelectField(
        choices=[("1,1", "Test precision")], default="1,1"
    )


class ExampleSettingsForm(SettingsForm):
    cluster = SelectField(
        *SettingsForm.cluster.args,
        **(
            SettingsForm.cluster.kwargs
            | {
                "choices": [
                    ("", ""),
                    ("1", "Test cluster", {"data-charge": -1}),
                    ("2", "Positive cluster", {"data-charge": 1}),
                    ("3", "Another positive cluster", {"data-charge": 2}),
                    ("4", "Neutral cluster", {"data-charge": 0}),
                ]
            }
        ),
    )
    simulation = FormField(ExampleSimulationForm)


@pytest.fixture
def form():
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "path": "/",
            "root_path": "",
            "headers": [],
            "server": ("testserver", 80),
            "app": app,
        }
    )
    settings = ExampleSettingsForm(request)
    settings.cluster.data = "1"
    return settings


def annotation(name):
    import csv

    from apitofsim.ingest.structures import catalogue, composition

    root = Path(__file__).resolve().parents[1] / "datasets"
    parts, _, _ = catalogue()
    for dataset, source in (
        ("alfaouri2022", "Alfaouri 2022"),
        ("besel2020", "Besel 2020"),
    ):
        with (root / f"{dataset}-annotations.csv").open() as stream:
            for row in csv.DictReader(stream):
                if row["name"] == name:
                    return dict(
                        name=name,
                        constituents=composition(row["composition"], parts),
                        variant={"label": row["label"] or None},
                        source=source,
                    )
    if name == "1A_1SA_qh_negative":
        return annotation("1A_1SA_negative") | {
            "variant": {"label": "qh"},
            "name": name,
        }
    raise ValueError(name)


@pytest.fixture
def cluster_db():
    db = ClusterDatabase((duckdb.connect(), None))
    db.create_tables()
    db.db.execute("alter table cluster alter charge set default -1")
    db.db.execute("alter table cluster add column ase_mol_id integer")
    db.db.execute(
        "INSERT INTO cluster (id, common_name, atomic_mass, electronic_energy, ase_mol_id) "
        "VALUES (1, 'Parent', 30, -3, NULL), "
        "(2, 'Other parent', 40, -4, NULL), (3, 'Product A', 10, -1, NULL), "
        "(4, 'Product B', 20, -1, NULL), (5, 'Unrelated', 50, 0, NULL)"
    )
    db.db.execute(
        "INSERT INTO pathway VALUES (10, 1, 3, 4), (11, 1, 3, 3), (12, 2, 3, 4)"
    )
    db.ase_db = None
    token = current_db.set(db)
    try:
        yield db
    finally:
        current_db.reset(token)
        db.close()


def test_cluster_choices_include_each_parent_once(cluster_db):
    choices = get_cluster_choices()
    assert choices[0] == ("", "")
    assert sorted(choices[1:]) == [
        (1, "Parent", {"data-charge": -1}),
        (2, "Other parent", {"data-charge": -1}),
    ]


def test_pathways_context_includes_only_selected_parent_and_products(form, cluster_db):
    context = pathways_context(form, 1)
    assert context["primary_cluster"] == (1, "Parent")
    clusters = list(context["clusters"])
    assert {cluster["id"] for cluster in clusters} == {1, 3, 4}
    assert all(cluster["ase_mol_id"] is None for cluster in clusters)
    pathways = {
        int(pathway["form"].pathway.data): pathway for pathway in context["pathways"]
    }
    assert set(pathways) == {10, 11}
    assert pathways[10]["product1"] == (3, "Product A")
    assert pathways[10]["product2"] == (4, "Product B")
    assert pathways[11]["product2"] == (3, "Product A")
    assert all(pathway["bonding_energy"] == 1 for pathway in pathways.values())
    assert [entry.name for entry in form.pathways] == ["pathways-0", "pathways-1"]


def test_recorded_pathways(cluster_db, page):
    from apitofsim.workflow import sql_files

    cluster_db.create_temp_views([sql_files.structure_names])
    cluster_db.db.execute("""
        CREATE TABLE multi_pathway_experiment_result AS
            SELECT 1 AS id, 42 AS experiment_run_id, 1 AS cluster_id, 6 AS n_escaped_total;
        CREATE VIEW multi_cluster_result AS SELECT * FROM multi_pathway_experiment_result;
        CREATE TABLE pathway_fragmentation (experiment_result_id INT, pathway_id INT, count INT);
        INSERT INTO pathway_fragmentation VALUES (1, 10, 2), (2, 11, 99);
    """)
    result = {"cluster": 1, "experiment": 42}
    context = pathway_results(cluster_db, result)
    assert context["total"] == 8
    assert context["survived"] == 6
    assert [p["id"] for p in context["pathways"]] == [10]
    template = templates.env.get_template("settings/_render_pathways.html")
    html = template.render(readonly=True, **context)
    assert "75.0%" in html and "25.0%" in html
    assert "<select" not in html and "<input" not in html
    page.set_content(html)
    for path in (
        "/analysis/bokeh/static/js/bokeh.min.js",
        "/viewer-components/api-spectrogram.js",
    ):
        page.add_script_tag(content=TestClient(app).get(path).text)
    page.wait_for_function("Bokeh.documents[0]?.get_model_by_name('spectrogram_peaks')")
    peaks = page.evaluate(
        "Bokeh.documents[0].get_model_by_name('spectrogram_peaks').data"
    )
    assert page.evaluate("""() => {
        const plot = Bokeh.index.roots[0].model;
        return [plot.sizing_mode, plot.height, plot.x_range.end, plot.y_range.end];
    }""") == ["stretch_width", 300, 52.5, 1]
    assert page.evaluate("Bokeh.index.roots[0].model.left[0].axis_line_color !== null")
    intensity = dict(zip(peaks["cluster_id"], peaks["intensity"], strict=True))
    assert intensity[3] > 0
    assert intensity[1] == pytest.approx(3 * intensity[3])

    cluster_db.db.execute("INSERT INTO pathway_fragmentation VALUES (1, 11, 0)")
    context = pathway_results(cluster_db, result)
    assert {p["id"]: p["count"] for p in context["pathways"]} == {10: 2, 11: 0}
    assert "(0.0%)" in template.render(readonly=True, **context)
    cluster_db.db.execute(
        "UPDATE pathway_fragmentation SET count = 5 WHERE pathway_id = 11 AND experiment_result_id = 1"
    )
    assert [p["id"] for p in pathway_results(cluster_db, result)["pathways"]] == [
        11,
        10,
    ]


def render(form, **context):
    form_errors, field_errors = settings_errors(form)
    return templates.env.get_template("settings/settings.html").render(
        request=form._request,
        form=form,
        form_errors=form_errors,
        field_errors=field_errors,
        **({"primary_cluster": None} | context),
    )


def load(page, form, hash="voltagecontrols", **context):
    # A route preserves a real origin and hash without starting Ray.
    page.route(
        "http://testserver/",
        lambda route: route.fulfill(
            body=render(form, **context)
            if route.request.method == "GET"
            else "<h1>Submitted</h1>"
        ),
    )
    page.route("http://testserver/static/**", lambda route: route.abort())

    def serve_asset(route):
        response = TestClient(app).get(route.request.url)
        assert response.is_success
        route.fulfill(body=response.content, content_type="text/javascript")

    page.route("http://testserver/viewer-components/**", serve_asset)
    page.route("http://testserver/analysis/bokeh/static/**", serve_asset)
    page.goto(f"http://testserver/#{hash}")
    page.add_style_tag(path=str(STATIC_CSS))
    page.add_script_tag(path=str(STATIC_JS))


def test_cluster_source_dialog(page, form, cluster_db):
    info = {
        "import_metadata": {
            "name": "Example dataset",
            "description": "Description with *emphasis*.",
            "citation": "Example citation. [DOI](https://example.com)",
        },
        "provenance": {"electronic_energy": "orca.energy + gaussian.zero_point_energy"},
        "sources": {
            "gaussian": {"src": "Gaussian output <literal>"},
            "orca": {"src": "ORCA output\n" + "x" * 1000},
            "xyz": {"ase": "H2"},
        },
    }
    cluster_db.db.execute(
        "UPDATE cluster SET import_info = ? WHERE id = 1", [json.dumps(info)]
    )
    context = pathways_context(form, 1)
    assert (
        next(c for c in context["clusters"] if c["id"] == 1)["source_name"]
        == "Example dataset"
    )
    assert "Gaussian output" not in render(form, **context)
    client = TestClient(
        Starlette(
            routes=[
                Route(
                    "/fragments/cluster-source/{cluster_id:int}",
                    cluster_source_fragment,
                )
            ]
        )
    )

    def source(route):
        token = current_db.set(cluster_db)
        try:
            response = client.get(route.request.url)
        finally:
            current_db.reset(token)
        assert response.status_code == 200
        route.fulfill(body=response.text)

    page.route("http://testserver/fragments/cluster-source/*", source)
    page.set_viewport_size({"width": 1000, "height": 900})
    load(page, form, "fragmentationpathways", **context)
    page.get_by_role("tab", name="Details").click()
    page.get_by_role("link", name="Example dataset").click()
    dialog = page.get_by_role("dialog", name="Cluster source")
    expect(dialog.get_by_role("heading", name="Example dataset")).to_be_visible()
    expect(dialog.locator("em")).to_have_text("emphasis")
    expect(dialog.get_by_role("link", name="DOI")).to_have_attribute(
        "href", "https://example.com"
    )
    expect(
        dialog.get_by_text("orca.energy + gaussian.zero_point_energy")
    ).to_be_visible()
    expect(dialog.locator("pre:visible")).to_have_text("Gaussian output <literal>")
    dialog.get_by_role("tab", name="ORCA").click()
    expect(dialog.locator("pre:visible")).to_contain_text("ORCA output")
    assert dialog.locator("pre:visible").evaluate(
        "el => el.scrollWidth <= el.clientWidth"
    )
    dialog.get_by_role("button", name="Close").click()
    expect(dialog).to_be_hidden()


def test_cluster_picker_filters_by_every_molecule_and_selects_the_matching_variant(
    page, form
):
    form.cluster.data = ""
    form.cluster.choices = [
        ("", ""),
        (1, "2A_3SA_negative", {"data-charge": -1}),
        (2, "2A_3SA_qh_negative", {"data-charge": -1}),
        (3, "1A_1SA_positive", {"data-charge": 1}),
        (4, "1B1A", {"data-charge": -1}),
    ]
    options = {
        id: {
            **cluster_display(**annotation(name)),
            "pathway_count": 10 if id == 4 else id,
        }
        for id, name, attrs in form.cluster.choices[1:]
    }
    options[3]["variant"] = "T248"
    for option in options.values():
        option["molecule_count"] = sum(part["count"] for part in option["constituents"])
    molecules = {
        part["text"]: part
        for option in options.values()
        for part in option["constituents"]
    }
    requested = []

    def pathways(route):
        requested.append(dict(parse_qsl(route.request.url.split("?", 1)[1]))["cluster"])
        route.fulfill(body="Updated pathways")

    page.route("http://testserver/fragments/pathways?*", pathways)
    load(
        page,
        form,
        "fragmentationpathways",
        cluster_options=options,
        molecule_filters=list(molecules.values()),
    )
    page.locator('label[for="cluster"]').click()
    dialog = page.get_by_role("dialog", name="Choose a cluster")
    search = dialog.get_by_role("searchbox", name="Search clusters")
    expect(search).to_be_focused()
    rows = dialog.locator("[data-cluster-option]:visible")
    expect(rows).to_have_count(4)
    name_heading = dialog.get_by_role("columnheader", name="cluster name", exact=True)
    expect(name_heading).to_have_attribute("aria-sort", "ascending")
    expect(rows.first).to_have_attribute("data-cluster-option", "4")
    expect(rows.last).to_have_attribute("data-cluster-option", "3")
    name_heading.get_by_role("button").click()
    expect(name_heading).to_have_attribute("aria-sort", "descending")

    pathways_heading = dialog.get_by_role("columnheader", name="# pathways", exact=True)
    pathways_heading.get_by_role("button").click()
    expect(pathways_heading).to_have_attribute("aria-sort", "ascending")
    expect(rows.locator("td:last-child")).to_have_text(["1", "2", "3", "10"])
    pathways_heading.get_by_role("button").click()
    expect(pathways_heading).to_have_attribute("aria-sort", "descending")
    expect(rows.locator("td:last-child")).to_have_text(["10", "3", "2", "1"])

    source_heading = dialog.get_by_role("columnheader", name="source", exact=True)
    source_heading.get_by_role("button").click()
    expect(source_heading).to_have_attribute("aria-sort", "ascending")
    expect(rows.locator("td:nth-child(3)")).to_have_text(
        ["Alfaouri 2022", "Besel 2020", "Besel 2020", "Besel 2020"]
    )
    extra_heading = dialog.get_by_role("columnheader", name="extra", exact=True)
    expect(extra_heading.get_by_role("button")).to_have_count(0)
    name_heading.get_by_role("button").click()
    expect(rows.first).to_have_attribute("data-cluster-option", "4")
    expect(rows.last).to_have_attribute("data-cluster-option", "3")
    expect(dialog.get_by_role("button", name="Select", exact=False)).to_have_count(0)
    empty_results = dialog.get_by_text("No clusters match these filters.")
    expect(empty_results).to_be_hidden()

    filters = dialog.get_by_role("complementary", name="Cluster filters")
    expect(filters.locator("legend, label[for]")).to_have_text(
        [
            "Source",
            "Charge",
            "Constituent ion",
            "Variant",
            "Number of pathways",
            "Molecules per cluster",
            "Other constituents",
        ]
    )
    expect(filters.get_by_role("checkbox")).to_have_count(0)
    ions = filters.get_by_role("group", name="Constituent ion")
    neutral = filters.get_by_role("group", name="Other constituents")
    bisulfate = ions.get_by_role("button", name="HSO₄⁻", exact=True)
    ammonia = neutral.get_by_role("button", name="NH₃", exact=True)
    molecule_name = ions.get_by_role("tooltip", name="bisulfate")
    expect(molecule_name).to_be_hidden()
    bisulfate.hover()
    expect(molecule_name).to_be_visible()
    hover_color = bisulfate.evaluate("el => getComputedStyle(el).backgroundColor")
    bisulfate.click()
    expect(bisulfate).to_have_attribute("aria-pressed", "true")
    assert (
        bisulfate.evaluate("el => getComputedStyle(el).backgroundColor") != hover_color
    )
    expect(dialog.locator("[data-cluster-option]:visible")).to_have_count(3)
    ammonia.click()
    expect(molecule_name).to_be_hidden()
    expect(dialog.locator("[data-cluster-option]:visible")).to_have_count(2)
    charge = dialog.get_by_label("Charge", exact=True)
    variant = dialog.get_by_label("Variant", exact=True)
    expect(variant.locator("option")).to_have_text(
        [
            "All variants",
            "Standard",
            "Low temperature conformer",
            "Quasi-harmonic correction",
        ]
    )
    variant.select_option(label="Low temperature conformer")
    expect(variant).to_have_value("T248")
    charge.select_option(label="Positive")
    expect(rows).to_have_count(1)
    expect(bisulfate).to_be_hidden()
    expect(ammonia).to_be_hidden()
    rows.get_by_role("button", name="T248").focus()
    expect(
        rows.get_by_role("tooltip", name="Low temperature conformer")
    ).to_be_visible()
    expect(variant.locator('option[value="qh"]')).to_have_count(0)
    charge.select_option(label="Negative")
    source = dialog.get_by_label("Source", exact=True)
    source.select_option(label="Alfaouri 2022")
    expect(rows).to_have_count(1)
    expect(ammonia).to_be_hidden()
    expect(variant.locator('option[value="qh"]')).to_have_count(0)
    source.select_option(label="Besel 2020")
    bisulfate.click()
    ammonia.click()
    expect(variant.locator("option")).to_have_text(
        ["All variants", "Standard", "Quasi-harmonic correction"]
    )
    variant.select_option(label="Quasi-harmonic correction")
    pathways_range = dialog.locator("rc-range-slider#cluster-pathways")
    expect(pathways_range.get_by_role("slider")).to_have_count(2)
    minimum_pathways = pathways_range.get_by_role(
        "slider", name="Number of pathways, minimum"
    )
    minimum_pathways.press("ArrowRight")
    minimum_pathways.press("ArrowRight")
    expect(empty_results).to_be_visible()
    minimum_pathways.press("ArrowLeft")
    size_range = dialog.locator("rc-range-slider#cluster-size")
    expect(size_range.get_by_role("slider")).to_have_count(2)
    maximum_size = size_range.get_by_role(
        "slider", name="Molecules per cluster, maximum"
    )
    maximum_size.press("ArrowLeft")
    expect(empty_results).to_be_visible()
    maximum_size.press("ArrowRight")
    search.fill("HSO4-")
    result = dialog.locator("[data-cluster-option]:visible")
    expect(result).to_have_count(1)
    expect(empty_results).to_be_hidden()
    result.get_by_role("button", name="qh", exact=True).hover()
    expect(
        result.get_by_role("tooltip", name="Quasi-harmonic correction")
    ).to_be_visible()
    pill = result.get_by_role("button", name="HSO₄⁻", exact=True)
    pill.hover()
    expect(result.get_by_role("tooltip", name="bisulfate")).to_be_visible()
    pill.focus()
    expect(result.get_by_role("tooltip", name="bisulfate")).to_be_visible()
    pill.click()
    expect(dialog).to_be_visible()
    expect(result.locator("sub")).to_have_text(["2", "2"])
    expect(pill).to_have_css("background-color", "rgb(255, 228, 230)")
    result.get_by_role("cell").first.click(position={"x": 2, "y": 2})
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("button", name="Change cluster")).to_be_focused()
    expect(page.get_by_role("button", name="Change cluster")).not_to_contain_text(
        "Besel 2020"
    )
    expect(page.locator("#cluster")).to_have_value("2")
    expect(page.locator("#pathways-target")).to_have_text("Updated pathways")
    assert requested == ["2"]

    page.set_viewport_size({"width": 375, "height": 700})
    page.get_by_role("button", name="Change cluster").click()
    assert dialog.bounding_box()["width"] <= 375
    dialog.get_by_role("button", name="Filters", exact=True).click()
    dialog.get_by_role("button", name="Reset filters").click()
    expect(dialog.locator("[data-cluster-option]:visible")).to_have_count(4)
    expect(minimum_pathways).to_have_attribute("aria-valuenow", "1")
    expect(maximum_size).to_have_attribute("aria-valuenow", "5")
    expect(ions.get_by_role("button", name="NH₄⁺", exact=True)).to_have_css(
        "background-color", "rgb(236, 253, 245)"
    )
    search.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator("#cluster")).to_have_value("2")


def test_grouped_pathway_variants_keep_separate_form_records(page, form, cluster_db):
    cluster_db.db.execute("""
        UPDATE cluster SET common_name = CASE id WHEN 1 THEN '1A_2SA_negative'
            WHEN 3 THEN '1A_1SA_negative' WHEN 4 THEN '1SA_neutral'
            ELSE common_name END;
        UPDATE cluster SET charge = 0 WHERE id = 4;
        INSERT INTO cluster (id, common_name, atomic_mass, electronic_energy, charge)
            VALUES (6, '1SA_withoutSymmetry_neutral', 20, -0.9, 0),
                   (7, '1A_1SA_qh_negative', 10, -0.9, -1);
        INSERT INTO pathway VALUES (13, 1, 6, 3), (14, 1, 7, 4), (15, 1, 7, 6);
    """)
    for i, name in cluster_db.db.execute(
        "select id,common_name from cluster where id in (1,3,4,6,7)"
    ).fetchall():
        data = annotation(name)
        cluster_db.db.execute(
            "insert into cluster_annotation values (?,?,?)",
            [i, json.dumps(data["constituents"]), json.dumps(data["variant"])],
        )
    context = pathways_context(form, 1)
    assert [len(group["variants"]) for group in context["pathway_groups"]] == [4, 1]
    page.set_viewport_size({"width": 1000, "height": 900})
    load(page, form, "fragmentationpathways", **context)
    spectrogram = page.get_by_role("tab", name="Spectrogram")
    details = page.get_by_role("tab", name="Details")
    expect(page.locator("api-spectrogram .bk-Canvas")).to_be_visible()
    page.evaluate("window.initialPlot = Bokeh.index.roots[0]")

    assert page.evaluate("""() => {
        const axis = initialPlot.model.left[0];
        return [axis.axis_label, axis.axis_line_color !== null, axis.ticker.ticks];
    }""") == ["Intensity", True, []]

    def expect_preview(ids):
        page.wait_for_function(
            """ids => {
            const peaks = Bokeh.documents[0].get_model_by_name('spectrogram_peaks').data;
            return initialPlot === Bokeh.index.roots[0] &&
                peaks.cluster_id.slice().sort().join() === ids.join() &&
                peaks.intensity.every(value => value === 0.5);
        }""",
            arg=ids,
            timeout=5000,
        )

    expect_preview([1, 3])
    expect(spectrogram).to_have_attribute("aria-selected", "true")
    parent = page.get_by_role("button", name=re.compile("^Inspect ")).first
    plot = page.locator("api-spectrogram")
    tools = plot.locator(".bk-ClickButton")
    expect(tools).to_have_count(2)
    assert tools.evaluate_all("buttons => buttons.map(button => button.title)") == [
        "Fullscreen",
        "Save",
    ]
    parent.hover(position={"x": 2, "y": 2})
    expect(plot).to_have_attribute("active-cluster", "1")
    tip = plot.get_by_role("tooltip")
    expect(tip.locator("molecule-pill").first).to_be_visible()
    parent.click(position={"x": 2, "y": 2})
    expect(spectrogram).to_have_attribute("aria-selected", "true")
    groups = page.locator("[data-pathway-group]")
    expect(groups).to_have_count(2)
    boxes = page.locator("[data-pathway-reaction]").all()
    assert (
        abs(boxes[0].bounding_box()["height"] - boxes[1].bounding_box()["height"]) <= 1
    )
    group = groups.filter(has=page.get_by_role("combobox", name="Variant for H₂SO₄"))
    expect(groups.filter(has_not=page.get_by_role("combobox"))).to_have_count(1)
    expect(group.locator("input[type=checkbox]:visible")).to_have_count(1)
    neutral = group.get_by_role("combobox", name="Variant for H₂SO₄", exact=True)
    ion = group.get_by_role("combobox", name="Variant for HSO₄⁻ · NH₃", exact=True)
    expect(group.get_by_role("combobox")).to_have_count(2)
    canvas = plot.locator(".bk-Canvas")
    point = page.evaluate("""() => ({
        x: initialPlot.frame.x_scale.compute(10),
        y: initialPlot.frame.y_scale.compute(0.25)
    })""")
    canvas.hover(position=point)
    expect(plot).to_have_attribute("active-cluster", "3")
    expect(plot.locator(".peak-marker")).to_have_count(2)
    expect(tip).to_contain_text("NH₃")
    expect(ion.locator("..")).to_have_class(re.compile("ring-blue-400"))
    canvas.click(position=point)
    expect(plot).to_have_attribute("selected-cluster", "3")
    expect(details).to_have_attribute("aria-selected", "true")
    spectrogram.click()
    expect(neutral).to_have_value("10")
    expect(neutral.locator("option")).to_have_text(["Standard", "Without symmetry"])
    expect(ion.locator("option")).to_have_text(["Standard", "qh"])
    group.get_by_role("button", name="H₂SO₄", exact=True).last.click()
    expect(details).to_have_attribute("aria-selected", "true")
    expect(
        page.get_by_role("tabpanel", name="Details").get_by_role(
            "button", name="H₂SO₄", exact=True
        )
    ).to_be_visible()
    assert (
        page.locator("[data-pathway-group]").first.evaluate(
            "el => Alpine.$data(el).current_cluster"
        )
        == 4
    )
    spectrogram.click()
    neutral.click(position={"x": 2, "y": 2})
    expect(neutral).to_be_focused()
    neutral.select_option(label="Without symmetry")
    expect(details).to_have_attribute("aria-selected", "true")
    expect_preview([1, 3])
    expect(neutral).to_have_value("13")
    assert group.evaluate("el => Alpine.$data(el).current_cluster") == 6
    expect(ion.locator("option:checked")).to_have_text("Standard")
    expect(group.locator("input[type=checkbox]:visible")).to_have_count(1)
    expect(group.locator("input[data-pathway-id='13']")).to_be_checked()
    expect(group.locator("input[data-pathway-id='10']")).not_to_be_checked()
    ion.select_option(label="qh")
    expect(neutral.locator("option:checked")).to_have_text("Without symmetry")
    expect(ion).to_have_value("15")
    group.get_by_role("button", name="qh", exact=True).hover()
    expect(
        group.get_by_role("tooltip", name="Quasi-harmonic correction")
    ).to_be_visible()
    expect_preview([1, 3, 7])
    group.get_by_role("checkbox").uncheck()
    expect_preview([1, 3])
    spectrogram.click()
    parent.click(position={"x": 2, "y": 2})
    expect(details).to_have_attribute("aria-selected", "true")
    page.set_viewport_size({"width": 1440, "height": 900})
    expect(page.get_by_role("tablist", name="Cluster views")).to_be_hidden()
    expect(page.locator("#mass-spectrogram")).to_be_visible()
    expect(page.get_by_role("tabpanel", name="Details")).to_be_visible()
    data = page.locator("form").evaluate("el => Array.from(new FormData(el))")
    restored = ExampleSettingsForm(form._request, formdata=FormData(data))
    restored_group = pathways_context(restored, 1, submitted=True)["pathway_groups"][0]
    assert (restored_group["selected"], restored_group["enabled"]) == (15, 0)
    legacy = [
        (name, value) for name, value in data if not name.endswith("-variant_selected")
    ]
    legacy.extend(
        (f"{name.removesuffix('-pathway')}-enabled", "y")
        for name, value in data
        if name.endswith("-pathway") and value in {"10", "13"}
    )
    old_form = ExampleSettingsForm(form._request, formdata=FormData(legacy))
    old_group = pathways_context(old_form, 1, submitted=True)["pathway_groups"][0]
    assert (old_group["selected"], old_group["enabled"]) == (10, 2)


def assert_voltages(page, values):
    for index, value in enumerate(values, 1):
        for kind in ("number", "range"):
            expect(
                page.locator(f'input[type="{kind}"][name="voltage-voltage{index}"]')
            ).to_have_value(str(value))


def test_automatic_voltage_defaults_and_notices(page, form):
    form.cluster.data = ""
    load(page, form, "fragmentationpathways")
    negative = VOLTAGES_NEGATIVE.magnitude.tolist()
    positive = VOLTAGES_POSITIVE.magnitude.tolist()
    assert_voltages(page, negative)
    notice = page.locator('[role="status"]').filter(has_text="Voltages have changed")
    expect(notice).to_have_count(0)
    page.select_option("#cluster", "2")
    assert_voltages(page, positive)
    expect(notice).to_have_text(
        "Voltages have changed to the default for positive clusters. ×"
    )
    page.set_viewport_size({"width": 375, "height": 800})
    assert notice.bounding_box()["width"] <= 375
    page.get_by_role("button", name="Dismiss voltage notice").click()
    page.select_option("#cluster", "3")
    expect(notice).to_have_count(0)
    assert_voltages(page, positive)
    page.select_option("#cluster", "1")
    assert_voltages(page, negative)
    expect(notice).to_contain_text("default for negative clusters")
    page.get_by_role("button", name="Dismiss voltage notice").click()
    page.select_option("#cluster", "4")
    page.select_option("#cluster", "")
    expect(notice).to_have_count(0)
    assert_voltages(page, negative)


@pytest.mark.parametrize("kind", ["number", "range"])
def test_edited_voltages_require_explicit_reset(page, form, kind):
    load(page, form)
    control = page.locator(f'input[type="{kind}"][name="voltage-voltage1"]')
    control.fill("-23")
    control.fill("-19")
    page.click('a[href="#fragmentationpathways"]')
    page.select_option("#cluster", "2")
    assert_voltages(page, VOLTAGES_NEGATIVE.magnitude.tolist())
    warning = page.locator('[role="status"]').filter(
        has_text="voltages have not changed"
    )
    expect(warning).to_contain_text("cluster charge has changed to positive")
    page.get_by_role("button", name="Dismiss voltage notice").click()
    page.select_option("#cluster", "1")
    expect(warning).to_contain_text("cluster charge has changed to negative")
    page.select_option("#cluster", "2")
    warning.get_by_role("link", name="Charges page").click()
    expect(page.locator('div[name="voltagecontrols"]')).to_be_visible()
    page.get_by_role("group", name="Linear acceleration").get_by_role(
        "button", name="Set to default"
    ).click()
    assert_voltages(page, VOLTAGES_POSITIVE.magnitude.tolist())
    expect(page.locator('[name="voltages_edited"]')).to_have_value("false")
    expect(warning).to_have_count(0)
    page.click('a[href="#fragmentationpathways"]')
    page.select_option("#cluster", "1")
    assert_voltages(page, VOLTAGES_NEGATIVE.magnitude.tolist())


def test_voltage_reset_clears_errors_without_selected_cluster(page, form):
    form.cluster.data = ""
    form.voltage.voltage1.data = -23
    form.voltage.voltage1.errors = ["Invalid voltage"]
    load(page, form)
    page.click('a[href="#voltagecontrols"]')
    page.get_by_role("group", name="Linear acceleration").get_by_role(
        "button", name="Set to default"
    ).click()
    assert_voltages(page, VOLTAGES_NEGATIVE.magnitude.tolist())
    number = page.locator('input[type="number"][name="voltage-voltage1"]')
    assert number.evaluate("el => el.validity.customError") is False
    expect(number).not_to_have_attribute("aria-invalid", "true")


@pytest.mark.parametrize("edited", [False, True])
def test_voltage_state_survives_failed_submission(page, form, edited):
    load(page, form, "fragmentationpathways")
    page.select_option("#cluster", "2")
    if edited:
        page.click('a[href="#voltagecontrols"]')
        page.locator('input[type="number"][name="voltage-voltage1"]').fill("23")
    submitted = ExampleSettingsForm(
        form._request,
        formdata=FormData(page.locator("form").evaluate("el => [...new FormData(el)]")),
    )
    submitted.simulation.realizations.errors = ["Invalid realizations"]
    load(page, submitted, "fragmentationpathways")
    expect(page.locator('[name="voltages_edited"]')).to_have_value(str(edited).lower())
    expected = VOLTAGES_POSITIVE.magnitude.tolist()
    if edited:
        expected[0] = 23
    assert_voltages(page, expected)
    page.click('a[href="#fragmentationpathways"]')
    page.select_option("#cluster", "1")
    if edited:
        assert_voltages(page, expected)
        expect(
            page.locator('[role="status"]').filter(has_text="voltages have not changed")
        ).to_be_visible()
    else:
        assert_voltages(page, VOLTAGES_NEGATIVE.magnitude.tolist())


def test_error_collection_and_order(form):
    form.form_errors = ["Form error"]
    form.gas.form.form_errors = ["Gas form error"]
    form.simulation.skimmer.tolerance.errors = ["Invalid tolerance"]
    form.pathways[0].fragmentation_energy.errors = ["Invalid energy"]
    form.gas.gas_molecule_mass.errors = ["Invalid mass"]
    form_errors, field_errors = settings_errors(form)
    assert form_errors == ["Form error", "Gas form error"]
    assert [error["tab"] for error in field_errors] == [
        "fragmentationpathways",
        "gas",
        "simulation",
    ]
    # Overrides in the test subclass get new WTForms creation counters.
    declared = [
        (name, field.creation_counter)
        for name, field in vars(SettingsForm).items()
        if hasattr(field, "creation_counter")
    ]
    assert [name for name, _ in sorted(declared, key=lambda item: item[1])] == [
        "cluster",
        "pathways",
        "gas",
        "instrument_model",
        "instrument",
        "voltage",
        "simulation",
        "voltages_edited",
    ]


def test_native_validation_reveals_first_tab(page, form):
    load(page, form, "gas")
    page.fill("#gas-adiabatic_index", "")
    page.click('a[href="#simulation"]')
    page.fill("#simulation-realizations", "")
    page.click('button[type="submit"]')
    expect(page.locator('div[name="gas"]')).to_be_visible()
    expect(page.locator("#gas-adiabatic_index")).to_be_focused()
    assert page.locator("#gas-adiabatic_index").evaluate("el => el.validationMessage")
    page.fill("#gas-adiabatic_index", "1.4")
    page.click('button[type="submit"]')
    expect(page.locator('div[name="simulation"]')).to_be_visible()
    expect(page.locator("#simulation-realizations")).to_be_focused()
    expect(page.locator('[role="alert"]')).to_have_count(0)


def test_server_errors_override_hash_and_clear(page, form):
    form.gas.gas_molecule_mass.errors = ["Invalid mass"]
    form.voltage.voltage1.errors = ["Invalid voltage"]
    form.simulation.skimmer.tolerance.errors = ["Invalid tolerance"]
    load(page, form, "simulation")
    mass = page.locator("#gas-gas_molecule_mass")
    expect(mass).to_be_focused()
    assert mass.evaluate("el => el.validationMessage") == "Invalid mass"
    page.locator('div[name="gas"] select').nth(1).select_option("gram")
    assert mass.evaluate("el => el.validity.customError") is False
    page.click('button[type="submit"]')
    number = page.locator('input[type="number"][name="voltage-voltage1"]')
    expect(number).to_be_focused()
    # Changing the paired slider clears the number input's custom error.
    page.locator('input[type="range"][name="voltage-voltage1"]').fill("-18")
    assert number.evaluate("el => el.validity.customError") is False
    page.click('button[type="submit"]')
    tolerance = page.locator("#simulation-skimmer-tolerance")
    expect(tolerance).to_be_focused()
    page.fill("#simulation-skimmer-tolerance", "0.00001")
    assert tolerance.evaluate("el => el.validity.customError") is False
    page.click('button[type="submit"]')
    expect(page.get_by_role("heading", name="Submitted")).to_be_visible()


def test_form_alert_dismissal_and_hidden_field_error(page, form):
    form.form_errors = ["Choose a compatible configuration. <script>alert(1)</script>"]
    form.gas.form.form_errors = ["Gas settings conflict."]
    form.instrument.instrument_geometry.length_of_first_chamber.errors = [
        "Invalid fixed length"
    ]
    form.instrument.quadrupole.half_distance_between_quadrupole_rods.errors = [
        "Invalid fixed radius"
    ]
    load(page, form)
    alert = page.locator('[role="alert"]')
    expect(alert).to_contain_text("Unable to run simulation")
    expect(alert).to_contain_text("Gas settings conflict.")
    expect(alert).not_to_contain_text("Invalid fixed length")
    expect(page.locator('div[name="instrument"]')).to_be_visible()
    expect(page.get_by_text("L0: Invalid fixed length", exact=True)).to_be_visible()
    expect(page.locator('a[href="#instrument"]')).to_be_focused()
    expect(page.get_by_text("Radius: Invalid fixed radius", exact=True)).to_be_visible()
    page.set_viewport_size({"width": 375, "height": 800})
    assert alert.bounding_box()["width"] <= 375 - 48
    page.get_by_role("button", name="Dismiss errors").click()
    expect(alert).not_to_be_visible()
    # A new response resets the local Alpine dismissal state.
    page.reload()
    page.add_script_tag(path=str(STATIC_JS))
    expect(alert).to_be_visible()


def test_quadrupole_radius_and_electrical_controls_are_independent(page, form):
    path = "/fragments/instrument"
    client = TestClient(Starlette(routes=[Route(path, instrument_fragment)]))
    page.route(
        f"http://testserver{path}*",
        lambda route: route.fulfill(body=client.get(route.request.url).text),
    )
    form.instrument.quadrupole.ac_quadrupole.errors = ["Invalid AC voltage"]
    load(page, form, "instrument")
    charges = page.locator('[name="voltagecontrols"]')
    electrical = charges.get_by_role(
        "group", name="Quadrupole (radial acceleration)", exact=True
    )
    linear = charges.get_by_role("group", name="Linear acceleration")
    ac = electrical.get_by_role("textbox", name="AC", exact=True)
    expect(ac).to_be_focused()
    expect(ac).to_have_attribute("aria-invalid", "true")
    electrical.get_by_role("button", name="Set to default").click()
    expect(ac).not_to_have_attribute("aria-invalid", "true")
    ac.locator("..").get_by_label("Unit").select_option("kilovolt")
    dc = electrical.get_by_role("textbox", name="DC", exact=True)
    rf = electrical.get_by_role("textbox", name="RF", exact=True)
    dc.fill("12")
    ac.fill("0.25")
    rf.fill("1600000")

    page.get_by_role("link", name="Geometries", exact=True).click()
    geometry = page.locator('[name="instrument"]').get_by_role(
        "group", name="Quadrupole Geometry", exact=True
    )
    radius = geometry.locator(
        "#instrument-quadrupole-half_distance_between_quadrupole_rods"
    )
    model = page.get_by_label("Instrument model")
    expect(radius).to_have_attribute("type", "hidden")
    model.select_option("custom")
    expect(radius).to_be_visible()
    radius.fill("0.007")
    page.get_by_role("link", name="Charges", exact=True).click()
    expect(dc).to_have_value("12")
    expect(ac).to_have_value("0.25")
    expect(rf).to_have_value("1600000")
    linear.get_by_role("button", name="Set to default").click()
    expect(ac).to_have_value("0.25")

    voltage = linear.locator('input[type="number"][name="voltage-voltage1"]')
    voltage.fill("-23")
    electrical.get_by_role("button", name="Set to default").click()
    expect(dc).to_have_value("0")
    expect(ac).to_have_value("0.2")
    expect(rf).to_have_value("1300000")
    expect(voltage).to_have_value("-23")
    assert ac.evaluate("el => new FormData(el.form).getAll(el.id)") == ["200 volt"]

    page.get_by_role("link", name="Geometries", exact=True).click()
    expect(radius).to_have_value("0.007")
    model.select_option("default")
    expect(radius).to_have_attribute("type", "hidden")


def test_invalid_post_preserves_pathways_and_custom_instrument(page, server):
    page.goto(server)
    page.click('a[href="#fragmentationpathways"]')
    page.select_option("#cluster", index=1)
    energy = page.locator(
        'input[name^="pathways-"][name$="-fragmentation_energy"]'
    ).first
    expect(energy).to_be_visible()
    enabled = page.locator('input[name^="pathways-"][name$="-enabled"]').first
    enabled.uncheck()
    energy_name = energy.get_attribute("name")
    enabled_name = enabled.get_attribute("name")
    page.click('a[href="#instrument"]')
    page.select_option("#instrument-select", "custom")
    angle = page.locator("#instrument-skimmer_geometry-angle_of_skimmer")
    expect(angle).to_be_visible()
    angle_name = angle.get_attribute("name")

    # Numeric controls cannot contain arbitrary text. Simulate a malformed POST
    # to exercise server validation and restoration of the rest of the form.
    def invalid_post(route):
        data = dict(parse_qsl(route.request.post_data, keep_blank_values=True))
        data[energy_name] = "invalid energy"
        data[angle_name] = "invalid angle"
        route.continue_(post_data=urlencode(data))

    page.route(server + "/", invalid_post, times=1)
    page.click('a[href="#simulation"]')
    page.click('button[type="submit"]')
    expect(page.locator(f'input[name="{energy_name}"]')).to_be_focused()
    expect(page.locator(f'input[name="{energy_name}"]')).to_have_attribute(
        "value", "invalid energy"
    )
    expect(page.locator(f'input[name="{enabled_name}"]')).not_to_be_checked()
    expect(page.locator('[role="alert"]')).to_have_count(0)
    page.locator(f'input[name="{energy_name}"]').fill("0.1")
    page.click('button[type="submit"]')
    expect(angle).to_be_focused()
    expect(angle).to_have_attribute("value", "invalid angle")
    assert angle.evaluate("el => el.validationMessage") == "Not a valid float value."


@pytest.mark.parametrize("value", ["", "None"])
def test_missing_cluster_errors_belong_to_cluster(form, value):
    submitted = ExampleSettingsForm(
        form._request, formdata=FormData({"cluster": value})
    )
    assert not submitted.cluster.validate(submitted)
    assert not submitted.pathways.validate(submitted)
    form_errors, field_errors = settings_errors(submitted)
    assert form_errors == []
    assert [error["name"] for error in field_errors] == ["cluster"]
    assert field_errors[0]["message"] == "This field is required."


def test_missing_cluster_native_and_server_errors(page, form):
    form.cluster.data = ""
    load(page, form, "simulation")
    page.click('button[type="submit"]')
    cluster = page.locator("#cluster")
    expect(cluster).to_be_focused()
    assert cluster.evaluate("el => el.validity.valueMissing")
    expect(
        page.get_by_text("Fragmentation pathway: This field is required.", exact=True)
    ).to_have_count(0)
    cluster.select_option("1")
    assert cluster.evaluate("el => el.validity.valid")
    page.click('button[type="submit"]')
    expect(page.get_by_role("heading", name="Submitted")).to_be_visible()

    # A bypassed native check must still report the missing cluster on the server.
    form.cluster.raw_data = [""]
    form.cluster.validate(form)
    form.pathways.validate(form)
    page.goto("about:blank")
    page.goto("http://testserver/#simulation")
    page.add_script_tag(path=str(STATIC_JS))
    expect(cluster).to_be_focused()
    assert cluster.evaluate("el => el.validationMessage") == "This field is required."
    expect(
        page.get_by_text("Fragmentation pathway: This field is required.", exact=True)
    ).to_have_count(0)
    cluster.select_option("1")
    assert cluster.evaluate("el => el.validity.customError") is False


@pytest.fixture
def config_form(form):
    from types import SimpleNamespace

    from vms.forms import Q_

    params = {
        10: (Q_(20, "K"), Q_(200_000, "K")),
        20: (Q_(20, "K"), Q_(100_000, "K")),
    }
    token = current_db.set(SimpleNamespace(get_histogram_params=params.get))
    form.simulation.histogram_precision.data = "10,20"
    form.simulation.realizations.data = 5
    form.voltage.voltage1.data = -23
    # Form iteration order must not determine the simulator's voltage order.
    form.voltage.form._fields = dict(reversed(form.voltage.form._fields.items()))
    form.gas.pressure_first_chamber.data = Q_(0.195, "kPa")
    form.gas.pressure_second_chamber.data = Q_(0.035, "mbar")
    form.instrument.quadrupole.dc_quadrupole.data = Q_(0.015, "kV")
    form.instrument.quadrupole.ac_quadrupole.data = Q_(0.25, "kV")
    form.instrument.quadrupole.radiofrequency_quadrupole.data = Q_(1.5, "MHz")
    form.instrument.quadrupole.half_distance_between_quadrupole_rods.data = Q_(6, "mm")
    # Exercise unit conversion as well as the geometry's positional contract.
    form.instrument.instrument_geometry.length_of_skimmer.data = Q_(0.7, "mm")
    try:
        yield form, params
    finally:
        current_db.reset(token)


def test_config_round_trip_uses_apitofsim_schema(config_form, output_db):
    import json

    import numpy as np
    from apitofsim.config import dump_to_raw
    from apitofsim.workflow.runners import DerivedDataPreparer

    from vms.forms import Q_

    form, _ = config_form
    form.pathways[0].pathway.process_formdata(["12"])
    arguments = form.get_data()
    assert arguments["pathways"] == [12]
    config = arguments["config"]
    assert set(arguments) == {"config", "pathways", "histogram_precision"}
    assert arguments["histogram_precision"] == (10, 20)
    assert set(config) == {
        "voltages",
        "quadrupole",
        "N",
        "bin_width",
        "energy_max",
        "energy_max_rate",
        "dc",
        "alpha_factor",
        "N_iter",
        "M_iter",
        "resolution",
        "tolerance",
        "T",
        "gas",
        "pressures",
        "lengths",
    }
    output_db.insert_config("webrun", config)
    stored = next(output_db.iter_configs()).config
    assert stored["N"] == 5
    np.testing.assert_array_equal(
        stored["voltages"].to("V").magnitude, [-23, -9, -7, -6, 11]
    )
    np.testing.assert_allclose(
        stored["lengths"].to("m").magnitude,
        [0.001, 0.00244, 0.101, 0.00448, 0.0007],
    )
    assert stored["bin_width"] == Q_(20, "K")
    assert stored["energy_max"] == Q_(200_000, "K")
    assert stored["energy_max_rate"] == Q_(100_000, "K")
    np.testing.assert_allclose(stored["pressures"].to("Pa").magnitude, [195, 3.5])
    assert stored["alpha_factor"] == Q_(0.25, "halfturn")
    assert stored["quadrupole"].dc_field == Q_(15, "V")
    assert stored["quadrupole"].ac_field == Q_(250, "V")
    assert stored["quadrupole"].radiofrequency == Q_(1.5, "MHz")
    assert stored["quadrupole"].r_quadrupole == Q_(6, "mm")
    assert stored["gas"].radius == config["gas"].radius
    assert json.loads(dump_to_raw(stored)) == json.loads(dump_to_raw(config))

    # The upstream skimmer reads the final length as rmax.
    import apitofsim

    captured = {}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            apitofsim.api,
            "_skimmer_with_parameters",
            lambda T0, P0, rmax, *args, **kwargs: captured.update(rmax=rmax),
        )
        DerivedDataPreparer(output_db)._run_skimmer(stored)
    assert captured["rmax"] == Q_(0.7, "mm")


@pytest.mark.parametrize("invalid", ["missing", "width"])
def test_config_rejects_incompatible_histograms(config_form, invalid):
    from vms.forms import Q_

    form, params = config_form
    if invalid == "missing":
        del params[20]
        message = "Selected histogram configuration is missing"
    else:
        params[20] = (Q_(10, "K"), Q_(100_000, "K"))
        message = "Density and rate histograms must use the same bin width"
    with pytest.raises(ValueError, match=message):
        form.get_data()


@pytest.mark.parametrize("tab", ["gas", "voltagecontrols", "simulation"])
@pytest.mark.parametrize("width", [320, 360, 390, 640, 768, 1280])
def test_settings_forms_fit_viewport(page, form, tab, width):
    page.set_viewport_size({"width": width, "height": 844})
    page.route("http://testserver/", lambda route: route.fulfill(body=render(form)))
    page.route(
        "http://testserver/static/**",
        lambda route: route.fulfill(
            path=STATIC_JS.parent
            / route.request.url.split("/static/", 1)[1].split("?")[0]
        ),
    )
    page.goto(f"http://testserver/#{tab}")
    panel = page.locator(f'div[name="{tab}"]')
    expect(panel).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for control in panel.locator('input:not([type="hidden"]), select').all():
        bounds = control.bounding_box()
        assert 0 <= bounds["x"] < bounds["x"] + bounds["width"] <= width

    if tab == "voltagecontrols" and width in (390, 1280):
        linear = panel.get_by_role("group", name="Linear acceleration").bounding_box()
        quadrupole = panel.get_by_role(
            "group", name="Quadrupole (radial acceleration)", exact=True
        ).bounding_box()
        if width == 390:
            assert linear["y"] + linear["height"] <= quadrupole["y"]
        else:
            assert linear["x"] + linear["width"] <= quadrupole["x"]
            assert linear["y"] == pytest.approx(quadrupole["y"], abs=1)
