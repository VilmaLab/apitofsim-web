export const pathways = (parent) => ({
    current_cluster: parent,
    active_cluster: null,
    active_view: 'spectrogram',

    selectCluster(id) {
        if (this.current_cluster !== id) {
            this.current_cluster = id;
            this.active_view = 'details';
        }
    },

    updatePreview() {
        const masses = JSON.parse(this.$root.dataset.masses);
        const ids = new Set([parent]);
        for (const input of this.$root.querySelectorAll('[data-products]:checked')) {
            for (const id of JSON.parse(input.dataset.products)) ids.add(id);
        }
        this.$root.querySelector('api-spectrogram').peaks = Array.from(ids)
            .filter(id => id in masses)
            .map(clusterId => ({clusterId, mass: masses[clusterId], intensity: 1}));
    },
});

export default (active, enabled) => ({
    active,
    enabled,
    revealedEnergy: '',

    chooseProduct(select) {
        if (this.current_cluster === Number(select.dataset.productId)) {
            this.selectCluster(Number(select.selectedOptions[0].dataset.productId));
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
        this.$dispatch('pathway-change');
    },
});
