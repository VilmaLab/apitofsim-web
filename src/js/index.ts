import AlpineModule from 'alpinejs'
import HtmxModule from 'htmx.org'
import 'htmx-ext-sse'
import '@rcarls/rc-range-slider/define';
import $3Dmol from '3dmol';
import {UnitSystem as UnitSystemCls} from './unitsystem.ts';
import clusterpicker from './clusterpicker.js';
import pathwaygroup from './pathwaygroup.js';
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

AlpineModule.data('quantityinput', quantityinput);
AlpineModule.data('clusterPicker', clusterpicker);
AlpineModule.data('pathwayGroup', pathwaygroup);
AlpineModule.data('settingsForm', settingsform);
AlpineModule.data('unitswitcher', unitswitcher);
AlpineModule.data('clusterStructure', () => {
  let viewer: ReturnType<typeof $3Dmol.createViewer> | undefined;
  let previousCoordinates: string | undefined;
  let previousBlock: string | undefined;
  let observer: ResizeObserver;
  return {
    blocks: {} as Record<string, Record<string, string>>,
    modes: {} as Record<string, string[]>,
    basis: 'constituents',
    fullscreen: false,
    preferredCoordinates: 'cluster',
    diagramPreference: null as string | null,
    get coordinates() {
      const blocks = this.blocks[this.basis];
      return blocks[this.preferredCoordinates] ? this.preferredCoordinates : Object.keys(blocks)[0];
    },
    get mode() {
      const preferred = this.diagramPreference;
      return preferred && this.modes[this.basis].includes(preferred) ? preferred : this.modes[this.basis][0];
    },
    init() {
      this.blocks = JSON.parse(this.$el.dataset.blocks!);
      this.modes = JSON.parse(this.$refs.availableModes.textContent!);
      if (!this.blocks.constituents) this.basis = 'geometry';
      const canvas = this.$refs.canvas;
      const draw = () => {
        if (!canvas.clientWidth || !canvas.clientHeight || this.mode !== '3D') return;
        const coord = this.coordinates;
        const block = this.blocks[this.basis][coord];
        if (!block) return;
        viewer ??= $3Dmol.createViewer(canvas, { backgroundColor: 'white' });
        viewer.resize();
        if (block !== previousBlock) {
          viewer.removeAllModels();
          viewer.addModel(block, 'sdf');
          viewer.setStyle({}, { stick: {} });
          viewer.setStyle({ bonds: 0 }, { sphere: { scale: 0.3 } });
          if (coord !== 'cluster' || coord !== previousCoordinates) viewer.zoomTo();
          previousBlock = block;
          previousCoordinates = coord;
        }
        viewer.render();
      };
      this.$watch('basis', () => this.$nextTick(draw));
      this.$watch('preferredCoordinates', () => this.$nextTick(draw));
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
