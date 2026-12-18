"""Optional audit of the figure readings using the authors' manuscript and PyMuPDF 1.26.6."""
import argparse
import hashlib
from pathlib import Path
import fitz
import pandas as pd
import numpy as np

HERE = Path(__file__).resolve().parent
PDF_SHA = '9579eeb27b523ec7534fbff16d1fcbb2b7b0565d5d1c86d5655e8e244ac01ae8'
# Page (zero-based), first bar, first rate curve, 0 and negative rate tick paths,
# rate span, first frequency curve, 60.0 and 59.8 Hz tick paths.
PANELS = {30: (3, 127, 435, 410, 386, .4, 521, 497, 469),
          40: (3, 139, 605, 585, 555, .5, 691, 667, 639),
          50: (4, 151, 430, 410, 380, .5, 516, 492, 464)}
UNITS = ['gen_0', 'gen_2', 'gen_4', 'gen_7', 'Storage_1', 'Storage_2', 'Storage_3',
         'gen_1', 'gen_3', 'gen_5', 'gen_6', 'gen_slack']


def extract(pdf):
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != PDF_SHA:
        raise ValueError('Different PDF layout. Recalibrate the vector path indices before use.')
    doc = fitz.open(pdf)
    bars = doc[3].get_drawings()
    y0 = bars[77]['rect'].y0
    scale = 1600/(y0-bars[110]['rect'].y0)
    paper = pd.read_csv(HERE/'paper.csv').set_index('pv_pct')
    for pv, (page, bar, rate, zero, low, span, freq, nominal, lower) in PANELS.items():
        d = doc[page].get_drawings()

        def delta(y, top, bottom, dy):
            ref = d[top]['rect'].y0
            return (y-ref)*dy/(d[bottom]['rect'].y0-ref)

        max_r = max(path['rect'].y1 for path in d[rate:rate+10])
        max_f = max(path['rect'].y1 for path in d[freq:freq+10])
        end = np.mean([path['items'][-1][-1].y for path in d[freq:freq+10]])
        readings = [delta(max_r, zero, low, span), 60-delta(max_f, nominal, lower, .2),
                    60-delta(end, nominal, lower, .2)]
        np.testing.assert_allclose(readings, paper.loc[pv].filter(like='approx_').values,
                                   atol=.000501, rtol=0)
        for i, unit in enumerate(UNITS):
            yield pv, unit, (y0-bars[bar+i]['rect'].y0)*scale


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('pdf', type=Path)
    p.add_argument('out', type=Path)
    args = p.parse_args()
    pd.DataFrame(extract(args.pdf), columns=['pv_pct', 'unit', 'approx_fig2_mw']).to_csv(
        args.out, index=False, float_format='%.4f')
