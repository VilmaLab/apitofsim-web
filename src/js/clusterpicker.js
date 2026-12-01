function normalize(text) {
    return text.normalize('NFKC').replaceAll(/[−⁻]/g, '-').toLowerCase();
}

const labelOrder = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

export default (bounds) => ({
    enhanced: false,
    selected: '',
    error: '',
    showFilters: false,
    search: '',
    polarity: '',
    molecules: [],
    source: '',
    variant: '',
    ranges: { ...bounds },
    matchingIds: [],
    sortColumn: '',
    sortDirection: 'ascending',

    init() {
        this.$nextTick(() => {
            this.selected = this.$refs.field.value;
            this.enhanced = true;
        });
    },

    updateMatches() {
        const terms = normalize(this.search).trim().split(/\s+/);
        const options = Array.from(this.$refs.results.querySelectorAll('[data-cluster-option]'))
            .map(row => row.dataset);
        this.matchingIds = options.filter(option =>
            (!this.polarity || Number(this.polarity) === Math.sign(Number(option.charge)))
            && (!this.source || this.source === option.source)
            && (!this.variant || this.variant === option.variant)
            && Object.entries(this.ranges).every(([key, [min, max]]) =>
                Number(option[key]) >= min && Number(option[key]) <= max)
            && this.molecules.every(molecule => option.molecules.split(' ').includes(molecule))
            && terms.every(term => normalize(option.search).includes(term))
        ).map(option => option.clusterOption);
    },

    setRange(key, endpoint, value) {
        const range = [...this.ranges[key]];
        range[endpoint] = value;
        if (range[0] > range[1]) range[1 - endpoint] = value;
        this.ranges[key] = range;
    },

    sortRows(column) {
        this.sortDirection = this.sortColumn === column && this.sortDirection === 'ascending'
            ? 'descending' : 'ascending';
        this.sortColumn = column;
        const direction = this.sortDirection === 'ascending' ? 1 : -1;
        const body = this.$refs.rows;
        const rows = Array.from(body.rows);
        rows.sort((a, b) => direction *
            labelOrder.compare(normalize(a.dataset[column]), normalize(b.dataset[column])));
        Alpine.mutateDom(() => body.append(...rows));
    },

    resetFilters() {
        this.search = this.polarity = this.source = this.variant = '';
        this.molecules = [];
        this.ranges = { ...bounds };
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
