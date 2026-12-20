"""Audit two single-step CalculiX decks in the supplied export format (mm, N)."""
import argparse
from pathlib import Path

import numpy as np


def check(ok, message):
    if not ok:
        raise ValueError(message)


def table(lines, cols, dtype=float, delimiter=','):
    a = np.loadtxt(lines, dtype=dtype, delimiter=delimiter, ndmin=2)
    check(a.shape[1] == cols and np.isfinite(a).all(), 'invalid numeric table')
    return a


def deck(path):
    blocks = {}
    for raw in path.read_text().upper().splitlines():
        line = ''.join(raw.split())
        if not line or line.startswith('**'):
            continue
        if line.startswith('*'):
            check(line not in blocks, 'duplicate ' + line)
            rows = blocks[line] = []
        else:
            rows.append(line)
    headers = ['*NODE,NSET=ALLN', '*ELEMENT,TYPE=C3D10,ELSET=BODY', '*NSET,NSET=FIX',
               '*MATERIAL,NAME=AL', '*ELASTIC', '*DENSITY',
               '*SOLIDSECTION,ELSET=BODY,MATERIAL=AL', '*BOUNDARY', '*STEP',
               '*STATIC', '*CLOAD', '*NODEPRINT,NSET=ALLN',
               '*NODEPRINT,NSET=FIX,TOTALS=ONLY', '*ENDSTEP']
    check(list(blocks) == headers, 'unexpected cards/order; require baseline template')
    nodes, elems, fix, mat, elastic, rho, section, bc, step, static, loads, u, rf, end = blocks.values()
    check(not (mat or section or step or static or end) and u == ['U'] and rf == ['RF'],
          'unexpected section, step or output data')
    check(bc in (['FIX,1,3'], ['FIX,1,3,0'], ['FIX,1,3,0.']), 'expected FIX,1,3 zero clamp')
    material = [*table(elastic, 2).ravel(), *table(rho, 1).ravel()]
    check(np.array_equal(material, [69000, .33, 2.7e-9]), 'material mismatch')
    n = table(nodes, 4)
    e = table(elems, 11, int)
    ids = n[:, 0].astype(int)
    index = {k: i for i, k in enumerate(ids)}
    check(len(index) == len(n) and np.array_equal(ids, n[:, 0]) and ids.min() > 0,
          'invalid node IDs')
    check(len(np.unique(e[:, 0])) == len(e), 'duplicate element IDs')
    t = np.array([[index[k] for k in row] for row in e[:, 1:]])
    check(len(np.unique(t)) == len(n), 'unused nodes')
    fixed = {index[int(k)] for row in fix for k in row.split(',') if k}
    force = np.zeros((len(n), 3))
    for k, d, value in table(loads, 3):
        check(d in (1, 2, 3), 'bad load DOF')
        force[index[k], int(d)-1] += value
    return ids, n[:, 1:], t, fixed, force


def skin(t):
    faces = t[:, [[0,1,2,4,5,6], [0,1,3,4,8,7], [1,2,3,5,9,8], [2,0,3,6,7,9]]].reshape(-1, 6)
    _, idx, counts = np.unique(np.sort(faces[:, :3]), axis=0, return_index=True, return_counts=True)
    check(counts.max() <= 2, 'nonmanifold face')
    return faces[idx[counts == 1]]


def bores(p, faces, fixed):
    expected = set()
    for x in (12, 48):
        for y in (10, 74):
            dx, dy, z = (p - [x, y, 0]).T
            on = (abs(np.hypot(dx, dy)-6) < 1e-6) & (z >= -1e-6) & (z <= 10+1e-6)
            f = faces[on[faces[:, :3]].all(axis=1)]
            check(on[f].all(), 'off-radius bore midside')
            expected.update(f.ravel())
            c = f[:, :3]
            angle = np.unwrap(np.arctan2(dy[c], dx[c]), axis=1)
            # Unroll corner triangles to check full circumference and height.
            area = abs(np.linalg.det(np.diff(np.stack([6*angle, z[c]], axis=2), axis=1))).sum()/2
            check(abs(area-120*np.pi) < 1e-4, f'incomplete bore {x,y}: area {area}')
            print(f'bore {x,y}: {len(f)} faces, {len(np.unique(f))} nodes, unfolded area {area:.7f}')
    check(expected == fixed, f'FIX missing {len(expected-fixed)}, extra {len(fixed-expected)}')


def pad(p, faces, force):
    f = faces[(abs(p[faces, 2]-44) < 1e-6).all(axis=1)]
    q = p[f]
    check(len(q) and (abs(q-[108,27,44]) <= [12.000001,5.000001,1e-6]).all(), 'pad extent')
    check(np.max(abs(q[:, 3:] - (q[:, :3]+q[:, [1,2,0]])/2)) < 1e-7, 'non-affine pad triangles')
    xy = q[:, :3, :2]
    area = abs(np.linalg.det(np.diff(xy, axis=1)))/2
    check((area > 0).all() and abs(area.sum()-240) < 1e-5, 'pad area')
    # Integrated quadratic triangle shape functions: corners zero, midsides A/3 each.
    weights = np.zeros(len(p))
    np.add.at(weights, f[:, 3:], area[:, None]/3)
    error = abs(force - weights[:, None]*[0,300,-1000]/240).max()
    total = force.sum(axis=0)
    print('pad area', area.sum(), 'force', total, 'max nodal error', error)
    check(error < 1e-6 and np.max(abs(total-[0,300,-1000])) < 1e-4, 'inconsistent traction')
    for d in (1, 2):
        center = force[:, d] @ p / total[d]
        print('force center DOF', d+1, center)
        check(np.max(abs(center-[108,27,44])) < 1e-5, 'load center')
    return f


def results(path, ids, total):
    rows = [r.split() for r in path.read_text().splitlines() if r.strip()]
    a, b = rows[2], rows[-2]
    check(a[:-1] == 'displacements (vx,vy,vz) for set ALLN and time'.split()
          and b[:-1] == 'total force (fx,fy,fz) for set FIX and time'.split()
          and float(a[-1]) == float(b[-1]) == 1, 'unexpected DAT headers/time')
    data = table([' '.join(r) for r in rows[3:-2]], 4, delimiter=None)
    order = np.argsort(ids)
    data = data[data[:, 0].argsort()]
    check(np.array_equal(ids[order], data[:, 0]), 'DAT node mismatch')
    reaction = table([' '.join(rows[-1])], 3, delimiter=None)[0]
    print('reaction', reaction, 'residual', reaction+total)
    check(np.max(abs(reaction+total)) < .001, 'reaction imbalance')
    return data[np.argsort(order), 1:]


def quality(p, t):
    # Quadratic mapping derivatives w.r.t. barycentric coordinates L2,L3,L4.
    grad = np.vstack([-np.ones(3), np.eye(3)])
    i, j = np.array([[0,1,2,0,1,2], [1,2,0,3,3,3]])
    q = p[t]
    mins = []
    for l in np.vstack([np.eye(4), .138196601125 + np.eye(4)/np.sqrt(5)]):
        dl = np.vstack([(4*l[:, None]-1)*grad, 4*(l[i,None]*grad[j]+l[j,None]*grad[i])])
        mins.append(np.linalg.det(dl.T @ q))
    det = np.min(mins, axis=0)
    print('sampled detJ mm^3 (corners + 4 Gauss), min/p1/median', np.percentile(det,[0,1,50]),
          'elements nonpositive', (det <= 0).sum())


def pad_center(p, f, u):
    for face in f:
        m = np.vstack([p[face[:3], :2].T, np.ones(3)])
        l = np.linalg.solve(m, [108,27,1])
        if l.min() >= -1e-8:
            return np.r_[l*(2*l-1), 4*l*l[[1,2,0]]] @ u[face]
    raise ValueError('pad center not found')


def audit(inp, dat):
    print(inp, dat)
    ids, p, t, fixed, force = deck(inp)
    print(len(p), 'nodes', len(t), 'elements; E 69000 nu .33 rho 2.7e-9')
    faces = skin(t)
    bores(p, faces, fixed)
    f = pad(p, faces, force)
    u = results(dat, ids, force.sum(axis=0))
    check(not u[list(fixed)].any(), 'nonzero clamp displacement')
    quality(p, t)
    norm = np.linalg.norm(u, axis=1)
    k = norm.argmax()
    print('peak mm', norm[k], 'node', ids[k], 'at', p[k], 'U', u[k])
    return norm[k], p[k], {tuple(x): v for x, v in zip(p,u)}, pad_center(p,f,u)


def compare(paths):
    a, x, u, c = audit(*paths[:2])
    b, y, v, d = audit(*paths[2:])
    print('peak delta mm', b-a, 'percent', 100*(b-a)/a, 'location shift', y-x)
    print('pad center interpolated U mm', c, d, 'delta', d-c)
    common = sorted(u.keys() & v.keys())
    check(common, 'no exactly common nodes')
    errors = np.linalg.norm([v[k]-u[k] for k in common], axis=1)
    print(len(common), 'exact common locations; RMS vector delta', np.sqrt(np.mean(errors**2)),
          'max', errors.max())
    for k in dict.fromkeys([common[errors.argmax()], (96,22,44), (120,32,44), (120,62,40)]):
        if k in u and k in v:
            print('at', np.asarray(k), 'U mm', u[k], v[k], 'delta', v[k]-u[k])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', type=Path, nargs=4, metavar='FILE', help='base.inp base.dat new.inp new.dat')
    try:
        compare(parser.parse_args().paths)
    except (ValueError, KeyError, IndexError, OSError) as exc:
        parser.exit(1, f'audit failed: {exc}\n')
