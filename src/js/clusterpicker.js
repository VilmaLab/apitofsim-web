function normalize(text) {
    return text.normalize('NFKC').replaceAll(/[−⁻]/g, '-').toLowerCase();
}

export default () => ({
    enhanced: false,
    selected: '',
    error: '',
    search: '',
    polarity: '',
    molecules: [],

    init() {
        this.$nextTick(() => {
            this.selected = this.$refs.field.value;
            this.enhanced = true;
        });
    },

    matches(option) {
        const search = normalize(option.search);
        const terms = normalize(this.search).trim().split(/\s+/);
        return (!this.polarity || Number(this.polarity) === Math.sign(Number(option.charge)))
            && this.molecules.every(molecule => option.molecules.split(' ').includes(molecule))
            && terms.every(term => search.includes(term));
    },

    get hasMatches() {
        return Array.from(this.$refs.results.querySelectorAll('[data-cluster-option]'))
            .some(option => this.matches(option.dataset));
    },

    choose(id) {
        const field = this.$refs.field;
        if (field.value !== id) {
            field.value = id;
            field.dispatchEvent(new Event('change', { bubbles: true }));
        }
        this.$refs.dialog.close();
    },
});
