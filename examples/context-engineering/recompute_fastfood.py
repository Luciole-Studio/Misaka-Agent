"""Recalculate employment changes directly from the authors' fixed-width archive."""

import argparse
import json
import re
import statistics
import zipfile
from collections import Counter
from pathlib import Path


def calculate(path):
    with zipfile.ZipFile(path) as archive:
        layout = archive.read('codebook').decode('cp437')
        spans = {key: slice(int(lo) - 1, int(hi)) for key, lo, hi in
                 re.findall(r'^([A-Z][A-Z0-9_]*)\s+(\d+)\s+(\d+)\s+\d+\.\d+', layout, re.MULTILINE)}
        rows = [{key: line[span].strip() for key, span in spans.items()}
                for line in archive.read('public.dat').decode('ascii').splitlines() if line.strip()]

    def fte(row, wave):
        values = [row[key + wave] for key in ('EMPFT', 'NMGRS', 'EMPPT')]
        if any(v in ('', '.') for v in values):
            return None
        fulltime, managers, parttime = map(float, values)
        return fulltime + managers + 0.5 * parttime

    results = {}
    for state_name, state_code in (('NJ', '1'), ('PA', '0')):
        state = [row for row in rows if row['STATE'] == state_code]
        pairs = [(fte(row, ''), fte(row, '2')) for row in state]
        before = [before for before, _ in pairs if before is not None]
        after = [after for _, after in pairs if after is not None]
        paired = [after - before for before, after in pairs if before is not None and after is not None]
        results[state_name] = {
            'stores':len(state), 'before_n':len(before), 'after_n':len(after), 'paired_n':len(paired),
            'before_mean':statistics.mean(before), 'after_mean':statistics.mean(after),
            'change_in_period_means':statistics.mean(after) - statistics.mean(before),
            'mean_paired_change':statistics.mean(paired),
            'status_2_counts':dict(sorted(Counter(row['STATUS2'] for row in state).items())),
        }
    return {'fields':len(spans), 'rows':len(rows), 'by_state':results,
            'did_period_means':results['NJ']['change_in_period_means'] - results['PA']['change_in_period_means'],
            'did_paired_changes':results['NJ']['mean_paired_change'] - results['PA']['mean_paired_change']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--output', type=Path)
    options = parser.parse_args()
    data = json.dumps(calculate(options.archive), indent=2) + '\n'
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(data, encoding='utf-8')
    else:
        print(data, end='')
