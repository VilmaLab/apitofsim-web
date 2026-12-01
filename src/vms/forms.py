import functools

from apitofsim.api import ureg
from apitofsim.transmission import VOLTAGES_NEGATIVE, VOLTAGES_POSITIVE
from markupsafe import Markup
from pint import Context
from starlette_wtf import StarletteForm
from wtforms import (
    BooleanField,
    FieldList,
    FloatField,
    Form,
    FormField,
    HiddenField,
    IntegerField,
    SelectField,
)
from wtforms.validators import DataRequired, InputRequired, Optional
from wtforms.widgets import HiddenInput
from wtforms.widgets import core as wtforms_widgets_core_module

from vms.db import get_connection
from vms.pintweb.wtforms import QuantityField
from vms.utils import PairedRangeInputWidget

Q_ = ureg.Quantity

particle_mass_context = Context()
particle_mass_context.add_transformation(
    "[mass]", "[mass] / [substance]", lambda ureg, value: value * ureg.avogadro_constant
)
particle_mass_context.add_transformation(
    "[mass] / [substance]", "[mass]", lambda ureg, value: value / ureg.avogadro_constant
)


# Cheeky monkeypatch to allow usage of htmx/alpine
def clean_key(key):
    key = key.rstrip("_")
    if (
        key.startswith("data_")
        or key.startswith("aria_")
        or key.startswith("hx_")
        or key.startswith("x_")
    ):
        key = key.replace("_", "-")
    return key


wtforms_widgets_core_module.clean_key = clean_key


class PairedVoltageField(FloatField):
    def process_formdata(self, valuelist):
        # The slider is submitted first and can round the adjacent number input.
        self.raw_data = valuelist[-1:]
        super().process_formdata(self.raw_data)


def mk_voltage_field(num, **kwargs):
    label = Markup(rf'<span class="italic">V<sub>{num}</sub></span>')
    return PairedVoltageField(
        label,
        **kwargs,
        validators=[InputRequired()],
        render_kw={
            "type": "range",
            "min": "-50",
            "max": "50",
            "step": "1",
        },
        widget=PairedRangeInputWidget(),
    )


class VoltageForm(Form):
    defaults = {
        "negative": VOLTAGES_NEGATIVE.to("V").magnitude.tolist(),
        "positive": VOLTAGES_POSITIVE.to("V").magnitude.tolist(),
    }
    voltage1 = mk_voltage_field(0, default=defaults["negative"][0])
    voltage2 = mk_voltage_field(1, default=defaults["negative"][1])
    voltage3 = mk_voltage_field(2, default=defaults["negative"][2])
    voltage4 = mk_voltage_field(3, default=defaults["negative"][3])
    voltage5 = mk_voltage_field(4, default=defaults["negative"][4])


class HiddenFloatField(FloatField):
    widget = HiddenInput()


class HiddenQuantityField(QuantityField):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # QuantityField.__init__ installs a QuantityInput on the instance, so the
        # class-level widget would otherwise be shadowed.
        self.widget = HiddenInput()


def mk_instrument_form(hidden):
    def maybe_quantity_field(*args, **kwargs):
        if hidden:
            return HiddenQuantityField(*args, **kwargs)
        else:
            return QuantityField(*args, **kwargs)

    def maybe_float_field(*args, **kwargs):
        if hidden:
            return HiddenFloatField(*args, **kwargs)
        else:
            return FloatField(*args, **kwargs)

    class InstrumentGeometryForm(Form):
        length_of_first_chamber = maybe_quantity_field(
            Markup("L<sub>0</sub>"),
            description="Length of the first chamber (up until the skimmer)",
            default=Q_(1.0e-3, "m"),
            units=["m", "mm"],
            validators=[InputRequired()],
        )
        length_of_skimmer = maybe_quantity_field(
            Markup("L<sub>sk</sub>"),
            description="Axial length of the skimmer",
            default=Q_(5.0e-4, "m"),
            units=["m", "mm"],
            validators=[InputRequired()],
        )
        length_between_skimmer_and_front_quadrupole = maybe_quantity_field(
            Markup("L<sub>1</sub>"),
            description="Distance from the skimmer to the front of the quadrupole in the second chamber",
            default=Q_(2.44e-3, "m"),
            units=["m", "mm"],
            validators=[InputRequired()],
        )
        length_between_front_quadrupole_and_back_quadrupole = maybe_quantity_field(
            Markup("L<sub>2</sub>"),
            description="Length of the quadrupole in the second chamber",
            default=Q_(0.101, "m"),
            units=["m", "mm"],
            validators=[InputRequired()],
        )
        length_between_back_quadrupole_and_2nd_skimmer = maybe_quantity_field(
            Markup("L<sub>3</sub>"),
            description="Distance from the back of the quadrupole in the second chamber up to the end of the chamber (up to the second skimmer)",
            default=Q_(4.48e-3, "m"),
            units=["m", "mm"],
            validators=[InputRequired()],
        )

    class SkimmerGeometryForm(Form):
        radius_at_smallest_cross_section_skimmer = maybe_quantity_field(
            "Radius",
            description="Radius of the skimmer opening at its narrowest point.",
            default=Q_(5.0e-4, "m"),
            units=["m", "mm"],
            validators=[InputRequired()],
        )
        angle_of_skimmer = maybe_float_field(
            "Angle",
            description="Skimmer angle expressed as a multiple of pi; 0.25 means pi/4.",
            default=0.25,
            validators=[InputRequired()],
        )

    class QuadrupoleForm(Form):
        electrical_fields = (
            "dc_quadrupole",
            "ac_quadrupole",
            "radiofrequency_quadrupole",
        )

        @property
        def electrical_defaults(self):
            return {
                self[name].id: [
                    self[name].default.magnitude,
                    str(self[name].default.units),
                ]
                for name in self.electrical_fields
            }

        dc_quadrupole = QuantityField(
            "DC",
            description="Direct-current voltage applied to the quadrupole.",
            default=Q_(0.0, "V"),
            units=["V", "kV"],
            validators=[InputRequired()],
        )
        ac_quadrupole = QuantityField(
            "AC",
            description="Alternating-current voltage applied to the quadrupole.",
            default=Q_(200.0, "V"),
            units=["V", "kV"],
            validators=[InputRequired()],
        )
        radiofrequency_quadrupole = QuantityField(
            "RF",
            description="Radio frequency of the quadrupole's alternating voltage.",
            default=Q_(1.3e6, "Hz"),
            units=["Hz", "kHz", "MHz"],
            validators=[InputRequired()],
        )
        half_distance_between_quadrupole_rods = maybe_quantity_field(
            "Radius",
            description="Half of the spacing between opposing quadrupole rods.",
            default=Q_(6.0e-3, "m"),
            units=["m", "mm"],
            validators=[InputRequired()],
        )

    class InstrumentForm(Form):
        instrument_geometry = FormField(InstrumentGeometryForm)
        skimmer_geometry = FormField(SkimmerGeometryForm)
        quadrupole = FormField(QuadrupoleForm)

    return InstrumentForm


BuiltInInstrumentForm = mk_instrument_form(hidden=True)
CustomInstrumentForm = mk_instrument_form(hidden=False)

INSTRUMENT_CHOICES = [("default", "Default"), ("custom", "Custom")]
INSTRUMENT_FORMS = {
    "default": BuiltInInstrumentForm,
    "custom": CustomInstrumentForm,
}


def instrument_form_class(model):
    # Unknown or missing models fall back to the fixed default instrument
    return INSTRUMENT_FORMS.get(model, BuiltInInstrumentForm)


class GasForm(Form):
    gas_molecule_radius = QuantityField(
        "Radius",
        description="Effective radius of a gas molecule used by the model.",
        validators=[InputRequired()],
        default=Q_(2.46e-10, "meters"),
        units=["meters", "pm", "angstroms"],
    )
    gas_molecule_mass = QuantityField(
        "Mass",
        description="Particle specified as mass of single molecule or molar mass.",
        default=Q_(4.8506e-26, "kg"),
        validators=[InputRequired()],
        units=["kg", "g", "g/mol"],
        contexts=(particle_mass_context,),
    )
    adiabatic_index = FloatField(
        description="Ratio of the gas heat capacities at constant pressure and volume.",
        default=1.4,
        validators=[InputRequired()],
    )

    temperature_ = QuantityField(
        "T",
        description="Gas temperature; you can enter it in kelvin or degrees Celsius.",
        validators=[InputRequired()],
        default=Q_(300.0, "K"),
        units=["K", "°C"],
    )
    pressure_first_chamber = QuantityField(
        Markup("P<sub>1</sub>"),
        description="Gas pressure in the first chamber.",
        default=Q_(300.0, "Pa"),
        units=["Pa", "mbar"],
        validators=[InputRequired()],
    )
    pressure_second_chamber = QuantityField(
        Markup("P<sub>2</sub>"),
        description="Gas pressure in the second chamber.",
        default=Q_(3.53, "Pa"),
        units=["Pa", "mbar"],
        validators=[InputRequired()],
    )


@functools.cache
def get_histogram_precision_choices():
    db = get_connection()
    dos_histograms = db.available_dos_histograms_query().fetchall()
    rate_histograms = db.available_rate_histograms_query().fetchall()
    # Configurations are independent; pair all matching widths, never row positions.
    histograms = sorted(
        (dos_width, dos_id, rate_id)
        for dos_id, dos_width in dos_histograms
        for rate_id, rate_width in rate_histograms
        if dos_width == rate_width
    )

    NAMES = ["superfine (slow)", "fine", "coarse (fast)"]
    # Databases built from a reduced dataset (such as the test database) can have
    # a different number of histogram configurations, in which case the only
    # meaningful label is the bin width.
    names = (
        NAMES
        if len(histograms) == len(NAMES) == len({width for width, _, _ in histograms})
        else [""] * len(histograms)
    )
    choices = [
        (
            f"{dos_id},{rate_id}",
            f"{name} [bin width = {width:.1f} K]".strip(),
        )
        for name, (width, dos_id, rate_id) in zip(names, histograms, strict=True)
    ]
    return choices


def get_default_histogram_precision():
    choices = get_histogram_precision_choices()
    return choices[1 if len(choices) > 1 else 0][0] if choices else None


class SkimmerPrecisionForm(Form):
    iterations_eq1 = IntegerField(
        description="Iteration limit for the first skimmer equation.",
        default=1000,
        validators=[InputRequired()],
    )
    iterations_eq2 = IntegerField(
        description="Iteration limit for the second skimmer equation.",
        default=1000,
        validators=[InputRequired()],
    )
    solved_points = IntegerField(
        description="Number of points used to solve the skimmer equations.",
        default=1000,
        validators=[InputRequired()],
    )
    tolerance = FloatField(
        description="Numerical tolerance for the skimmer calculation.",
        default=1.0e-8,
        validators=[InputRequired()],
    )


class SimulationForm(Form):
    realizations = IntegerField(
        description="Number of simulated particle runs.",
        default=1000,
        validators=[InputRequired()],
    )
    histogram_precision = SelectField(
        "Histogram precision",
        description="Bin width for the input histograms; finer bins take longer to process.",
        choices=get_histogram_precision_choices,
        validators=[InputRequired()],
        default=get_default_histogram_precision,
    )
    skimmer = FormField(SkimmerPrecisionForm)


def get_cluster_choices():
    clusters = (
        get_connection()
        .clusters_query(parents_only=True)
        .select("id, common_name, charge")
        .fetchall()
    )

    return [("", "")] + [
        (id, name, {"data-charge": charge}) for id, name, charge in clusters
    ]


class SingleFragmentationPathwayForm(Form):
    pathway = IntegerField(
        "Fragmentation pathway",
        validators=[InputRequired()],
        widget=HiddenInput(),
    )
    enabled = BooleanField("Enabled", default=True)
    fragmentation_energy = FloatField(validators=[Optional()])
    variant_selected = HiddenField()


class SettingsForm(StarletteForm):
    cluster = SelectField(
        "Cluster",
        choices=get_cluster_choices,
        validators=[DataRequired()],
        coerce=lambda value: "" if value in (None, "None", "") else str(value),
    )
    pathways = FieldList(FormField(SingleFragmentationPathwayForm), min_entries=1)
    gas = FormField(GasForm)
    instrument_model = SelectField(
        "Instrument model",
        choices=INSTRUMENT_CHOICES,
        default="default3000",
    )
    instrument = FormField(BuiltInInstrumentForm)
    voltage = FormField(VoltageForm)
    simulation = FormField(SimulationForm)
    voltages_edited = HiddenField(default="false")

    def __init__(self, request, *args, **kwargs):
        formdata = kwargs.get("formdata")
        model = formdata.get("instrument_model") if formdata is not None else None
        instrument_cls = instrument_form_class(model)
        # Bind the same instrument schema the rendered fragment used, so the
        # server parses and validates what the client actually submitted.
        self._unbound_fields = [
            (name, FormField(instrument_cls) if name == "instrument" else field)
            for name, field in type(self)._unbound_fields
        ]
        super().__init__(request, *args, **kwargs)

    def submitted_settings(self):
        def values(fields):
            for field in fields:
                if isinstance(field, FormField):
                    yield from values(field.form)
                elif isinstance(field, FieldList):
                    yield from values(field.entries)
                elif field is not getattr(self, "csrf_token", None):
                    yield from ((field.name, value) for value in field.raw_data or ())
                    if isinstance(field, QuantityField) and field.view_unit:
                        yield f"{field.name}-view-unit", field.view_unit

        return list(values(self))

    def get_data(self):
        from apitofsim import CONFIG_FIELDS, build_config

        data = self.data
        result = {}
        result["pathways"] = [
            pathway["pathway"] for pathway in data["pathways"] if pathway["enabled"]
        ]
        gas = data["gas"]
        geometry = data["instrument"]["instrument_geometry"]
        skimmer = data["instrument"]["skimmer_geometry"]
        quadrupole = data["instrument"]["quadrupole"]
        histogram_precision = tuple(
            int(x) for x in data["simulation"]["histogram_precision"].split(",")
        )
        result["histogram_precision"] = histogram_precision
        histograms = tuple(
            get_connection().get_histogram_params(x) for x in histogram_precision
        )
        density_params, rate_params = histograms
        if density_params is None or rate_params is None:
            raise ValueError("Selected histogram configuration is missing")
        bin_width, energy_max = density_params
        rate_bin_width, energy_max_rate = rate_params
        if bin_width != rate_bin_width:
            raise ValueError("Density and rate histograms must use the same bin width")
        result["config"] = build_config(
            lengths={
                "L0": geometry["length_of_first_chamber"],
                "Lsk": geometry["length_of_skimmer"],
                "L1": geometry["length_between_skimmer_and_front_quadrupole"],
                "L2": geometry["length_between_front_quadrupole_and_back_quadrupole"],
                "L3": geometry["length_between_back_quadrupole_and_2nd_skimmer"],
            },
            voltages={
                component: Q_(data["voltage"][f"voltage{i}"], "V")
                for i, component in enumerate(CONFIG_FIELDS["voltages"].components, 1)
            },
            pressures={
                "first": gas["pressure_first_chamber"],
                "second": gas["pressure_second_chamber"],
            },
            gas={
                "radius": gas["gas_molecule_radius"],
                "mass": gas["gas_molecule_mass"],
                "adiabatic_index": gas["adiabatic_index"],
            },
            quadrupole={
                "dc_field": quadrupole["dc_quadrupole"],
                "ac_field": quadrupole["ac_quadrupole"],
                "radiofrequency": quadrupole["radiofrequency_quadrupole"],
                "r_quadrupole": quadrupole["half_distance_between_quadrupole_rods"],
            },
            N=data["simulation"]["realizations"],
            bin_width=bin_width,
            energy_max=energy_max,
            energy_max_rate=energy_max_rate,
            dc=skimmer["radius_at_smallest_cross_section_skimmer"],
            alpha_factor=Q_(skimmer["angle_of_skimmer"], "multiple_of_PI"),
            N_iter=data["simulation"]["skimmer"]["iterations_eq1"],
            M_iter=data["simulation"]["skimmer"]["iterations_eq2"],
            resolution=data["simulation"]["skimmer"]["solved_points"],
            tolerance=data["simulation"]["skimmer"]["tolerance"],
            T=gas["temperature_"],
        )
        return result


def settings_errors(form):
    """Separate form-wide messages from leaf errors, retaining their owning tab."""
    form_errors = []
    field_errors = []
    tabs = {
        "cluster": "fragmentationpathways",
        "pathways": "fragmentationpathways",
        "gas": "gas",
        "instrument_model": "instrument",
        "instrument": "instrument",
        "instrument-quadrupole": "voltagecontrols",
        "instrument-quadrupole-half_distance_between_quadrupole_rods": "instrument",
        "voltage": "voltagecontrols",
        "simulation": "simulation",
    }

    def visit_form(current, tab=None):
        form_errors.extend(current.form_errors)
        for field in current:
            if field is form.pathways and form.cluster.data in (None, "None", ""):
                continue
            visit_field(field, tabs.get(field.name, tab))

    def visit_field(field, tab):
        if isinstance(field, FormField):
            visit_form(field.form, tab)
        elif isinstance(field, FieldList):
            for entry in field:
                visit_field(entry, tab)
        elif field.errors:
            field_errors.append(
                {
                    "id": field.id,
                    "name": field.name,
                    "label": Markup(field.label.text).striptags(),
                    "tab": tab,
                    "message": "\n".join(field.errors),
                }
            )

    visit_form(form)
    return form_errors, field_errors
