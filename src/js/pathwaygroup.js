export default (active, enabled) => ({
    active,
    enabled,
    revealedEnergy: '',

    chooseVariant(id, checked) {
        this.active = id;
        this.enabled = Number(checked);
        if (this.$refs.variant) this.$refs.variant.value = id;
        for (const control of this.$refs.toggles.querySelectorAll('input[type="checkbox"]')) {
            control.checked = checked && control.dataset.pathwayId === id;
        }
        htmx.trigger(this.$root, 'pathway-change');
    },
});
