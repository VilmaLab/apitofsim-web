export default (active, enabled) => ({
    active,
    enabled,
    revealedEnergy: '',

    chooseProduct(select) {
        if (this.current_cluster === Number(select.dataset.productId)) {
            this.current_cluster = Number(select.selectedOptions[0].dataset.productId);
        }
        this.active_cluster = null;
        this.chooseVariant(select.value, this.enabled > 0);
    },

    chooseVariant(id, checked) {
        this.active = id;
        this.enabled = Number(checked);
        for (const control of this.$refs.toggles.querySelectorAll('input[type="checkbox"]')) {
            control.checked = checked && control.dataset.pathwayId === id;
        }
        htmx.trigger(this.$root, 'pathway-change');
    },
});
