"""Refresh the custom system workflow in the single-file CLI."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT/'skills/capexp/scripts'


def main():
    path = ROOT/'CapExp.py'
    text = path.read_text(encoding='utf-8')
    start = text.index('def reduce_schedule(')
    end = text.index('# STUDY\n',start)
    structured = (SCRIPTS/'structured.py').read_text(encoding='utf-8')
    structured = structured[structured.index('def reduce_schedule('):]
    text = text[:start]+structured.rstrip().replace('def solve(s,arrays,','def structured_solve(s,arrays,')+'\n\n\n'+text[end:]
    start = text.index('# PRIMARY RESPONSE\n') if '# PRIMARY RESPONSE\n' in text else text.index('# NETWORK LP\n')
    end = text.index('# NETWORK LP\n')
    primary = (SCRIPTS/'primary.py').read_text(encoding='utf-8')
    text = text[:start]+'# PRIMARY RESPONSE\n'+primary[primary.index('def primary_controls('):].rstrip()+'\n\n\n'+text[end:]
    for filename, label, marker, following in [
        ('system_input', 'SYSTEM INPUT', 'FIELDS={', 'PRIMARY RESPONSE'),
        ('network_lp', 'NETWORK LP', 'class Constraints:', 'DYNAMICS'),
        ('dynamics', 'DYNAMICS', 'ANDES_VERSION = ', 'TDS REPORT'),
    ]:
        source = (SCRIPTS / (filename+'.py')).read_text(encoding='utf-8')
        block = source[source.index(marker):].rstrip().replace('def validate(data):', 'def validate_grid(data):')
        start = text.index('# '+label+'\n') + len(label) + 3
        end = text.index('# '+following+'\n', start)
        text = text[:start]+block+'\n\n\n'+text[end:]
    start = text.index('# TOPOLOGY BEGIN') if '# TOPOLOGY BEGIN' in text else text.index('# CUSTOM\n')
    end = text.index('\ndef main():', text.index('# CUSTOM\n'))
    topology = (SCRIPTS/'topology.py').read_text(encoding='utf-8')
    topology = topology.rsplit("\nif __name__ == '__main__':", 1)[0].replace('def main():', 'def topology_main():')
    custom = (SCRIPTS/'custom.py').read_text(encoding='utf-8').split('def execute(', 1)[1]
    custom = 'def execute('+custom.replace('data=validate(raw)', 'data=validate_grid(raw)')
    text = text[:start]+'# TOPOLOGY BEGIN\n'+topology+'\n# TOPOLOGY END\n\n# CUSTOM\n'+custom+'\n'+text[end:]
    report_start = text.index('def write_dynamic_report(')
    report_end = text.index('# TOPOLOGY BEGIN')
    report = (SCRIPTS/'tds_report.py').read_text(encoding='utf-8').split('def write_dynamic_report(', 1)[1]
    text = text[:report_start]+'def write_dynamic_report('+report+'\n\n'+text[report_end:]
    path.write_text(text, encoding='utf-8')


if __name__ == '__main__':
    main()
