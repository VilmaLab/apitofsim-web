import type { AtomSpec } from '3dmol';

// Rasterize the union of the convex hulls of bonded sphere pairs. A hull is
// the sweep of a sphere whose centre and radius both interpolate linearly.
export function envelope(atoms: AtomSpec[], indices: number[]) {
  const balls = indices.map(i => ({
    x: atoms[i].x!, y: atoms[i].y!, z: atoms[i].z!,
    radius: atoms[i].elem === 'H' ? 0.6 : 0.85,
  }));
  const step = 0.14; // Å
  const axis = (key: 'x' | 'y' | 'z') => {
    const min = Math.min(...balls.map(b => b[key] - b.radius)) - step;
    const max = Math.max(...balls.map(b => b[key] + b.radius)) + step;
    return { min, size: 1 + Math.ceil((max - min) / step) };
  };
  const x = axis('x'), y = axis('y'), z = axis('z');
  const data = new Uint8Array(x.size * y.size * z.size);
  const local = new Map(indices.map((index, i) => [index, i]));
  for (const [i, index] of indices.entries()) {
    const neighbours = (atoms[index].bonds ?? []).filter(j => local.has(j));
    // A reassigned H can be isolated within its declared molecule.
    if (!neighbours.length) neighbours.push(index);
    for (const j of neighbours) {
      if (j < index) continue;
      const a = balls[i], b = balls[local.get(j)!];
      const dx = b.x - a.x, dy = b.y - a.y, dz = b.z - a.z, dr = b.radius - a.radius;
      const quadratic = dx*dx + dy*dy + dz*dz - dr*dr;
      let offset = 0;
      for (let ix = 0; ix < x.size; ix++) {
        const px = x.min + ix * step - a.x;
        for (let iy = 0; iy < y.size; iy++) {
          const py = y.min + iy * step - a.y;
          for (let iz = 0; iz < z.size; iz++, offset++) {
            if (data[offset]) continue;
            const pz = z.min + iz * step - a.z;
            // Minimize |p - t*d|² - (radius + t*dr)² on the segment.
            const linear = px*dx + py*dy + pz*dz + a.radius*dr;
            const t = quadratic > 0 ? Math.max(0, Math.min(1, linear / quadratic)) : Number(dr > 0);
            if (px*px + py*py + pz*pz - a.radius*a.radius + t*(t*quadratic - 2*linear) <= 0) {
              data[offset] = 1;
            }
          }
        }
      }
    }
  }
  return {
    data, origin: { x: x.min, y: y.min, z: z.min },
    size: { x: x.size, y: y.size, z: z.size },
    unit: { x: step, y: step, z: step },
  };
}
