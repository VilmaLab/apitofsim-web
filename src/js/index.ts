import AlpineModule from 'alpinejs'
import HtmxModule from 'htmx.org'
import 'htmx-ext-sse'
import '@rcarls/rc-range-slider/define';
import $3Dmol, { type GLShape } from '3dmol';
import { envelope, type Constituent } from './constituent-envelope.ts';
import {UnitSystem as UnitSystemCls} from './unitsystem.ts';
import clusterpicker from './clusterpicker.js';
import pathwaygroup, { pathways } from './pathwaygroup.js';
import quantityinput from './quantityinput.js';
import settingsform from './settingsform.js';
import unitswitcher from './unitswitcher.js';
import './svg-focus.ts';

declare global {
  var Alpine: typeof AlpineModule;
  var htmx: typeof HtmxModule;
  var UnitSystem: typeof UnitSystemCls;
}

window.htmx = HtmxModule;
window.UnitSystem = UnitSystemCls;

// Load the matching BokehJS runtime only on pages that mount a spectrum.
AlpineModule.directive('spectrogram', () => {
  if (document.querySelector('script[src="/viewer-components/api-spectrogram.js"]')) return;
  for (const src of ['/analysis/bokeh/static/js/bokeh.min.js', '/viewer-components/api-spectrogram.js']) {
    const script = document.createElement('script');
    script.async = false;
    script.src = src;
    document.head.append(script);
  }
});

AlpineModule.data('quantityinput', quantityinput);
AlpineModule.data('clusterPicker', clusterpicker);
AlpineModule.data('pathways', pathways);
AlpineModule.data('pathwayGroup', pathwaygroup);
AlpineModule.data('settingsForm', settingsform);
AlpineModule.data('unitswitcher', unitswitcher);
AlpineModule.data('clusterStructure', () => {
  let viewer: ReturnType<typeof $3Dmol.createViewer> | undefined;
  let overlay: { groups: Constituent[][] } | null;
  let envelopes: GLShape[][] | undefined;
  const atomGroups: Record<string, (number | null)[]> = {};
  let currentTip: HTMLElement | undefined;
  let previousBlock: string | undefined;
  let observer: ResizeObserver;
  return {
    blocks: {} as Record<string, Record<string, string>>,
    modes: {} as Record<string, string[]>,
    representation: 'geometry',
    overlayMode: 'constituents',
    selectedGroup: null as number | null,
    hoveredGroup: null as number | null,
    color(group: number) {
      const palette = ['#7c3aed', '#eb7900', '#0086cb', '#00966f', '#d73977', '#996633', '#475569'];
      return palette[group % palette.length];
    },
    fullscreen: false,
    preferredCoordinates: 'cluster',
    diagramPreference: null as string | null,
    get cluster() {
      return this.mode === '3D' && this.preferredCoordinates === 'cluster' && !!this.blocks.geometry?.cluster;
    },
    get basis(): string {
      return this.cluster ? 'geometry' : this.representation;
    },
    get coordinates() {
      return this.cluster ? 'cluster' : 'molecule';
    },
    get availableModes(): string[] {
      const modes = this.modes[this.representation];
      if (this.preferredCoordinates === 'cluster' && this.blocks.geometry?.cluster) {
        return ['3D', ...modes.filter(mode => mode !== '3D')];
      }
      return this.blocks[this.representation].molecule ? modes : modes.filter(mode => mode !== '3D');
    },
    get mode(): string {
      const preferred = this.diagramPreference;
      return preferred && this.availableModes.includes(preferred) ? preferred : this.availableModes[0];
    },
    chooseCoordinates(coord: string) {
      this.preferredCoordinates = coord;
      if (coord === 'molecule' && !this.blocks[this.representation].molecule) {
        this.representation = this.blocks.geometry?.molecule ? 'geometry' : 'constituents';
      }
    },
    hideMolecule() {
      if (!currentTip) return;
      currentTip.hidden = true;
      currentTip = undefined;
      this.$refs.moleculeTip.hidden = true;
    },
    identifyMolecule(event: MouseEvent) {
      if (event.buttons) return this.hideMolecule();
      const target = event.target as Element;
      const basis = this.basis;
      let group: number | null | undefined;
      if (target instanceof HTMLCanvasElement && viewer) {
        // 3Dmol ray casting uses normalized device coordinates.
        const x = 2 * event.offsetX / target.clientWidth - 1;
        const y = 1 - 2 * event.offsetY / target.clientHeight;
        const atom = viewer.targetedObjects(x, y, {})[0]?.clickable;
        if (atom) group = atomGroups[basis][atom.index];
      } else if (target instanceof SVGElement) {
        const atom = target.getAttribute('class')?.match(/\batom-(\d+)\b/);
        if (atom) group = atomGroups[basis][Number(atom[1])];
      }
      if (group == null) return this.hideMolecule();
      const tip = this.$refs.moleculeTip;
      const item = tip.querySelector<HTMLElement>(`[data-basis="${basis}"]`)!.children[group] as HTMLElement;
      if (currentTip !== item) {
        if (currentTip) currentTip.hidden = true;
        currentTip = item;
        item.hidden = tip.hidden = false;
      }
      const rect = this.$refs.diagram.getBoundingClientRect();
      const left = event.clientX - rect.left + 12;
      const top = event.clientY - rect.top - tip.offsetHeight - 12;
      tip.style.left = Math.min(left, rect.width - tip.offsetWidth - 5) + 'px';
      tip.style.top = (top < 0 ? event.clientY - rect.top + 12 : top) + 'px';
    },
    init() {
      this.blocks = JSON.parse(this.$el.dataset.blocks!);
      this.modes = JSON.parse(this.$refs.availableModes.textContent!);
      overlay = JSON.parse(this.$el.dataset.overlay!);
      for (const list of this.$refs.moleculeTip.querySelectorAll<HTMLElement>('[data-basis]')) {
        atomGroups[list.dataset.basis!] = JSON.parse(list.dataset.groups!);
      }
      if (!overlay) this.overlayMode = 'none';
      if (!this.blocks.geometry) this.representation = 'constituents';
      const canvas = this.$refs.canvas;
      const draw = () => {
        this.hideMolecule();
        if (!canvas.clientWidth || !canvas.clientHeight || this.mode !== '3D') return;
        const block = this.blocks[this.basis][this.coordinates];
        if (!block) return;
        viewer ??= $3Dmol.createViewer(canvas, { backgroundColor: 'white' });
        viewer.resize();
        if (block !== previousBlock) {
          viewer.removeAllShapes();
          envelopes = undefined;
          viewer.removeAllModels();
          viewer.addModel(block, 'sdf', { keepH: true });
          // Enable intersection geometry for targetedObjects on the molecular model.
          viewer.setClickable({}, true, () => {});
          viewer.setStyle({}, { stick: {} });
          viewer.setStyle({ bonds: 0 }, { sphere: { scale: 0.3 } });
          viewer.zoomTo();
          if (this.cluster) viewer.zoom(0.9);
          previousBlock = block;
        }
        const showGroups = this.cluster && this.overlayMode === 'constituents';
        if (showGroups && overlay && !envelopes) {
          const atoms = viewer.getModel().selectedAtoms({});
          envelopes = overlay.groups.map((copies, group) => copies.map(copy =>
            viewer!.addIsosurface(envelope(atoms, copy), {
              color: this.color(group), isoval: 0.5, smoothness: 3,
            })
          ));
        }
        const active = this.hoveredGroup ?? this.selectedGroup;
        envelopes?.forEach((shapes, group) => {
          for (const shape of shapes) {
            shape.updateStyle({
              hidden: !showGroups || (active !== null && active !== group),
              opacity: active === null ? 0.3 : 0.48,
            });
          }
        });
        viewer.render();
      };
      this.$watch('[basis, mode, coordinates, overlayMode, selectedGroup, hoveredGroup]', () => this.$nextTick(draw));
      observer = new ResizeObserver(draw);
      observer.observe(canvas);
    },
    destroy() { observer.disconnect(); viewer?.clear(); },
  };
});
AlpineModule.data('coordinateCloud', () => ({
  init() {
    const viewer = $3Dmol.createViewer(this.$el, { backgroundColor: 'white' });
    viewer.addModel(this.$el.dataset.xyz!, 'xyz');
    viewer.setStyle({}, {sphere: {scale: 0.3}});
    viewer.zoomTo();
    viewer.render();
  },
}));
AlpineModule.data('simulationProgress', () => ({
  stage: 0,
  latest: 0,
  fraction: 0,
  timer: 0,
  percent() {
    return this.latest < 2 ? this.latest * 10 : 20 + Math.floor(80 * this.fraction);
  },
  follow() {
    clearTimeout(this.timer);
    this.stage = this.latest;
  },
  peek(direction: number, active: boolean) {
    clearTimeout(this.timer);
    this.stage += direction;
    if (active && this.stage < this.latest) {
      this.timer = window.setTimeout(() => this.follow(), 5000);
    }
  },
}));

AlpineModule.data('resultFrame', () => ({
  observer: null as ResizeObserver | null,
  observe() {
    this.observer?.disconnect();
    const frame = this.$el as HTMLIFrameElement;
    const body = frame.contentDocument?.body;
    if (!body) return;
    // Observe natural content height, not the iframe viewport: plots and
    // transmission results can grow or shrink after the initial load.
    this.observer = new ResizeObserver(() => {
      frame.style.height = `${Math.ceil(body.getBoundingClientRect().height)}px`;
    });
    this.observer.observe(body);
  },
  destroy() {
    this.observer?.disconnect();
  },
}));
AlpineModule.data('tabHover', () => ({
  hovered: null as string | null,
  pointer: null as string | null,
  move(event: PointerEvent) {
    if (event.pointerType === 'touch') return;
    const pointer = `${event.clientX},${event.clientY}`;
    // Reflow can produce pointer events without the cursor actually moving.
    if (pointer === this.pointer) return;
    this.pointer = pointer;
    const item = (event.target as Element).closest('[role="tab"]');
    if (item?.parentElement === event.currentTarget) {
      this.hovered = item.getAttribute('aria-label');
    }
  },
  clear() {
    this.hovered = null;
    this.pointer = null;
  },
}));

AlpineModule.data('draggableToggle', () => ({
  x: null as number | null,
  y: null as number | null,
  moved: false,
  drag: null as { id: number; x: number; y: number; left: number; top: number } | null,
  position() {
    const rect = this.$el.getBoundingClientRect();
    this.x ??= rect.left;
    this.y ??= rect.top;
  },
  clamp() {
    if (this.x === null || this.y === null) return;
    this.x = Math.max(8, Math.min(this.x, innerWidth - this.$el.offsetWidth - 8));
    this.y = Math.max(8, Math.min(this.y, innerHeight - this.$el.offsetHeight - 8));
  },
  nudge(x: number, y: number) {
    this.position();
    this.x = this.x! + x;
    this.y = this.y! + y;
    this.clamp();
  },
  start(event: PointerEvent) {
    if (event.button !== 0) return;
    this.position();
    this.moved = false;
    this.drag = { id: event.pointerId, x: event.clientX, y: event.clientY, left: this.x!, top: this.y! };
    this.$el.setPointerCapture(event.pointerId);
  },
  move(event: PointerEvent) {
    if (!this.drag || this.drag.id !== event.pointerId) return;
    const x = event.clientX - this.drag.x;
    const y = event.clientY - this.drag.y;
    this.moved ||= Math.hypot(x, y) > 4;
    if (this.moved) {
      this.x = this.drag.left + x;
      this.y = this.drag.top + y;
      this.clamp();
    }
  },
  end(event: PointerEvent) {
    if (this.$el.hasPointerCapture(event.pointerId)) this.$el.releasePointerCapture(event.pointerId);
    this.drag = null;
  },
}));

window.Alpine = AlpineModule;
AlpineModule.start();

function responsiveTabs(list: HTMLElement) {
  const canvas = document.createElement('canvas');
  const context = canvas.getContext('2d');
  if (!context) return;

  let scheduled = false;
  const update = () => {
    scheduled = false;
    const items = Array.from(list.querySelectorAll<HTMLElement>(':scope > li[role="tab"]'));
    if (!items.length) return;

    // SSE can replace the items; apply the row's hover state to the new markup.
    items.forEach(item => {
      item.dataset.hovered = String(item.getAttribute('aria-label') === list.dataset.hoverLabel);
    });

    const listStyle = getComputedStyle(list);
    const gap = parseFloat(listStyle.columnGap) || 0;
    const labelGap = parseFloat(listStyle.getPropertyValue('--tab-label-gap')) || 0;
    const widths = items.map(item => {
      const pill = item.querySelector<HTMLElement>('.tab-pill')!;
      const label = pill.querySelector<HTMLElement>('.tab-label')!;
      const icon = pill.querySelector<HTMLElement>('.icon')!;
      const pillStyle = getComputedStyle(pill);
      const labelStyle = getComputedStyle(label);
      context.font = labelStyle.font;
      const text = Math.ceil(context.measureText(label.textContent?.trim() || '').width + 2);
      label.style.setProperty('--label-width', `${text}px`);
      const iconOnly = icon.getBoundingClientRect().width
        + parseFloat(pillStyle.paddingLeft) + parseFloat(pillStyle.paddingRight)
        + parseFloat(pillStyle.borderLeftWidth) + parseFloat(pillStyle.borderRightWidth);
      return { iconOnly, full: iconOnly + labelGap + text };
    });

    const spaces = gap * (items.length - 1);
    const natural = widths.reduce((sum, width) => sum + width.full, spaces);
    const icons = widths.reduce((sum, width) => sum + width.iconOnly, spaces);
    const about = list.hasAttribute('data-has-about')
      ? natural - widths[0].full + widths[0].iconOnly
      : natural;
    const active = icons + Math.max(...widths.map(width => width.full - width.iconOnly));
    const available = list.clientWidth;

    list.dataset.mode = available >= natural ? 'natural'
      : list.hasAttribute('data-has-about') && available >= about ? 'about-icon'
      : available >= active ? 'active' : 'icons';
  };

  const schedule = () => {
    if (!scheduled) {
      scheduled = true;
      requestAnimationFrame(update);
    }
  };
  new ResizeObserver(schedule).observe(list);
  new MutationObserver(schedule).observe(list, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ['aria-selected', 'data-hover-label'],
  });
  document.fonts.ready.then(schedule);
  schedule();
}

document.querySelectorAll<HTMLElement>('[data-responsive-tabs]').forEach(responsiveTabs);

function responsiveActions(row: HTMLElement) {
  const context = document.createElement('canvas').getContext('2d');
  if (!context) return;
  let scheduled = false;
  const update = () => {
    scheduled = false;
    if (!row.clientWidth) return;
    const buttons = Array.from(row.querySelectorAll<HTMLElement>('a, button'))
      .filter(button => button.getClientRects().length);
    const gap = parseFloat(getComputedStyle(row).columnGap) || 0;
    const natural = buttons.reduce((width, button) => {
      const style = getComputedStyle(button);
      const label = button.querySelector<HTMLElement>('.action-label');
      context.font = label ? getComputedStyle(label).font : style.font;
      const text = Math.ceil(context.measureText(label?.textContent?.trim() || '').width);
      return width + (button.querySelector('.icon')?.getBoundingClientRect().width || 0)
        + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight)
        + parseFloat(style.borderLeftWidth) + parseFloat(style.borderRightWidth)
        + text + (text ? parseFloat(style.columnGap) || 0 : 0);
    }, gap * Math.max(0, buttons.length - 1));
    row.dataset.icons = String(natural > row.clientWidth);
  };
  const schedule = () => {
    if (!scheduled) {
      scheduled = true;
      requestAnimationFrame(update);
    }
  };
  new ResizeObserver(schedule).observe(row);
  new MutationObserver(schedule).observe(row, {
    childList: true, subtree: true, characterData: true,
    attributes: true, attributeFilter: ['style'],
  });
  document.fonts.ready.then(schedule);
  schedule();
}

document.querySelectorAll<HTMLElement>('.page-action').forEach(responsiveActions);
