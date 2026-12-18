"""Render the two comparison figures using only the results of run.py."""
from pathlib import Path
import argparse
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
import numpy as np
import pandas as pd

NAVY, GRAY, BLUE, TEAL, RED = '#132f45', '#425d70', '#145fac', '#007f78', '#bc471d'
plt.rcParams.update({'font.size': 11, 'text.color': NAVY, 'axes.labelcolor': GRAY,
                     'xtick.color': GRAY, 'ytick.color': GRAY, 'axes.spines.top': False,
                     'axes.spines.right': False, 'axes.spines.left': False,
                     'axes.edgecolor': '#b8cad3', 'axes.axisbelow': True,
                     'xtick.major.size': 0, 'ytick.major.size': 0, 'axes.titleweight': 'bold',
                     'axes.titlecolor': NAVY, 'legend.frameon': False})


def title(fig, heading, note):
    fig.text(.044, .948, heading, weight='bold', fontsize=21)
    fig.text(.045, .895, note, color=GRAY, fontsize=12)


def capacities(folder):
    u = pd.read_csv(folder/'units.csv')
    fig, axes = plt.subplots(1, 3, figsize=(13, 6.4), sharey=True)
    fig.subplots_adjust(left=.135, right=.982, top=.76, bottom=.115, wspace=.12)
    title(fig, 'IEEE 39-bus system   /   Installed capacity',
          'Each marker is a reading from Figure 2. The bars show the independently optimized capacity at each site.')
    names = ['PV 1', 'PV 2', 'PV 3', 'PV 4', 'Storage 1', 'Storage 2', 'Storage 3',
             'Oil', 'OCGT', 'CCGT', 'Coal', 'Slack']
    for ax, (pv, site) in zip(axes, u.groupby('pv_pct')):
        y = np.arange(len(site))
        ax.barh(y, site.capacity_mw, color=[TEAL]*4 + [BLUE]*3 + ['#778d9d']*5, height=.58)
        ax.scatter(site.approx_fig2_mw, y, s=42, marker='D', color='white', edgecolor=NAVY,
                   linewidth=1.4, zorder=4)
        ax.set_yticks(y, names)
        ax.set_ylim(11.6, -.6)
        ax.set_xticks([0, 400, 800, 1200, 1600])
        ax.set_xlim(0, 1650)
        ax.set_title(f'{pv}% PV', pad=13, loc='left')
        ax.set_xlabel('MW', labelpad=8)
        ax.grid(axis='x', color='#dfebf1')
    fig.savefig(folder/'capacity.png', dpi=150, facecolor='white')
    plt.close(fig)


def converters(runs, folder):
    fig, axes = plt.subplots(1, 3, figsize=(13, 5.5))
    fig.subplots_adjust(left=.084, right=.979, top=.677, bottom=.20, wspace=.15)
    title(fig, 'Grid-forming response   /   Additional active power',
          'The four PV plants start at available output. Any positive PV response requires an additional energy source or prior curtailment.')
    handles = [Line2D([0], [0], lw=2.5, color=c) for c in [RED, BLUE]]
    fig.legend(handles, ['Four REGF2 solar plants', 'Three REGF2 batteries'], ncol=2,
               loc='upper left', bbox_to_anchor=(.035, .864))
    for i, (ax, pv) in enumerate(zip(axes, [30, 40, 50])):
        df = pd.read_csv(runs/'regf2'/f'PV{pv}'/'response.csv')
        time = df.seconds - 5
        ax.set_title(f'{pv}% PV', loc='left', pad=10)
        for units, color in [(['gen_0', 'gen_2', 'gen_4', 'gen_7'], RED),
                             (['Storage_1', 'Storage_2', 'Storage_3'], BLUE)]:
            power = df[[k+'_mw' for k in units]].sum(axis=1)
            delta = power - power.iloc[0]
            ax.plot(time, delta, color=color, lw=2.2)
            ax.text(19.6, delta.iloc[-1]+18, f'+{delta.iloc[-1]:.1f} MW', color=color,
                    ha='right', weight='bold')
        ax.set(xlim=(-.6, 20.1), ylim=(-30, 590), xlabel='Time after trip (s)')
        ax.grid(axis='y', color='#deeaee')
        if i == 0:
            ax.set_ylabel('Change from pre-trip output (MW)')
        else:
            ax.tick_params(labelleft=False)
    fig.text(.044, .043, 'The curves show the first 20 s. Labels give the increase at 60 s. '
             'The primary case uses nameplate MW limits and audits solar availability separately.',
             color=GRAY, fontsize=10)
    fig.savefig(folder/'power.png', dpi=150, facecolor='white')
    plt.close(fig)


def frequency(runs, folder):
    f = pd.read_csv(folder/'frequency.csv').query("group == 'bus'").set_index('pv_pct')
    fig, axes = plt.subplots(2, 3, figsize=(13, 8))
    fig.subplots_adjust(left=.088, right=.973, top=.748, bottom=.135, wspace=.16, hspace=.48)
    title(fig, 'IEEE 39-bus system   /   Response to the 1,200 MW trip',
          'ANDES REGF2 grid-forming case. The first 250 ms reveal a local dip at bus 35 that rotor speeds do not capture.')
    labels = ['Bus 35', 'Generator at bus 36', 'Surviving synchronous COI', 'Paper nadir estimate']
    handles = [Line2D([0], [0], lw=2.4, color=c, ls='--' if c == GRAY else '-')
               for c in [RED, BLUE, TEAL, GRAY]]
    fig.legend(handles, labels, ncol=4, loc='upper left', bbox_to_anchor=(.036, .875))
    for i, (pv, ref) in enumerate(f.iterrows()):
        df = pd.read_csv(runs/'regf2'/f'PV{pv}'/'frequency.csv')
        t = (df.seconds - 5).to_numpy()
        for j, ax in enumerate(axes[:, i]):
            ax.grid(axis='y', color='#deeaee')
            ax.axvline(0, color='#b8cad3', lw=.9)
            if i == 0:
                ax.set_ylabel('Frequency (Hz)', labelpad=8)
            else:
                ax.tick_params(labelleft=False)
            if j == 0:
                ax.set_title(f'{pv}% PV', loc='left', pad=10)
                ax.plot(t*1000, df.bus_35, color=RED, lw=2)
                ax.plot(t*1000, df.gen_6, color=BLUE, lw=1.8)
                ax.plot(t*1000, df.sg_coi, color=TEAL, lw=1.8)
                ax.set(xlim=(-8, 250), ylim=(58.52, 60.1), yticks=[58.6, 59, 59.5, 60],
                       xlabel='Time after trip (ms)')
                ax.text(.31, .07, f'Bus nadir  {ref.nadir_hz:.3f} Hz', color=RED,
                        weight='bold', transform=ax.transAxes)
            else:
                ax.axhline(ref.approx_paper_nadir_hz, color=GRAY, lw=1.3, ls='--')
                ax.plot(t, df.gen_6, color=BLUE, lw=1.5)
                ax.plot(t, df.sg_coi, color=TEAL, lw=2)
                ax.set(xlim=(-.2, 8), ylim=(59.5, 60.2), yticks=[59.6, 59.8, 60, 60.2],
                       xlabel='Time after trip (s)')
                ax.text(.18, .08, f'60 s minimum  {df.gen_6.min():.3f} Hz', color=BLUE,
                        weight='bold', transform=ax.transAxes)
    fig.text(.046, .035, 'COI is the inertia-weighted mean speed of surviving synchronous units. '
             'Dashed lines use the lowest values read from Figures 4, 5 and 8.', fontsize=10, color=GRAY)
    fig.savefig(folder/'frequency.png', dpi=150, facecolor='white')
    plt.close(fig)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('runs', type=Path)
    args = p.parse_args()
    capacities(args.runs/'results')
    frequency(args.runs, args.runs/'results')
    converters(args.runs, args.runs/'results')
