"""Midpoint beam model adapted from lighter; mm, N, g."""
from math import sqrt


def estimate(start, tip, web):
    bending = shear = mass = 0
    for i in range(12000):
        x = (i + 0.5) / 100
        hole, boss = (2 * sqrt(max(0, r*r - (x-75)**2)) for r in (6, 9))
        flange = 40 - (40-tip)*(x-start)/(115-start) if start < x < 115 else 40
        core = max(web, boss) if 5 < x < 115 else 40
        inertia = (112*(flange-hole) + 16*(core-hole))/3
        # F dx = 100 * .01; approximate effective shear height 6 mm.
        bending += (120-x)**2 / (69000*inertia)
        shear += 2.66 / (69000*6*(core-hole))
        mass += (flange+core-2*hole)*4*.01*.0027
    return bending, shear, mass


p, q, _ = estimate(58, 9, 3)
for dims in [(67,10,4), (73,10,4), (75,10,5), (78,10,5), (80,10,6), (85,12,6)]:
    d, s, m = estimate(*dims)
    peak = .644056 + d-p + s-q
    print(dims, m, peak, 1.05*peak)
