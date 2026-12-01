#!/usr/bin/env python3
"""Export only report charts, captions and populated tables to a landscape PDF."""
import argparse
from html.parser import HTMLParser
from pathlib import Path
import textwrap
from urllib.parse import unquote, urlparse

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages


class ReportContent(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.figures, self.tables = [], []
        self.figure = self.table = self.row = self.cell = None
        self.capture = None
        self.heading = ''
        self.in_caption = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('h2', 'h3'):
            self.capture = []
        elif tag == 'figure':
            self.figure = dict(title='', caption='', image='')
        elif tag == 'img' and self.figure is not None:
            self.figure['image'] = attrs.get('src', '')
        elif tag == 'figcaption':
            self.in_caption = True
        elif tag == 'table':
            self.table = dict(title=self.heading, rows=[])
        elif tag == 'tr' and self.table is not None:
            self.row = []
        elif tag in ('td', 'th') and self.row is not None:
            self.cell = []

    def handle_data(self, value):
        if self.capture is not None:
            self.capture.append(value)
        if self.in_caption and self.figure is not None:
            self.figure['caption'] += value
        if self.cell is not None:
            self.cell.append(value)

    def handle_endtag(self, tag):
        if tag in ('h2', 'h3') and self.capture is not None:
            title = ''.join(self.capture).strip()
            if self.figure is not None:
                self.figure['title'] = title
            else:
                self.heading = title
            self.capture = None
        elif tag == 'figcaption':
            self.in_caption = False
        elif tag == 'figure' and self.figure is not None:
            self.figure['caption'] = self.figure['caption'].removesuffix(' SVG · PNG').strip()
            if self.figure['image']:
                self.figures.append(self.figure)
            self.figure = None
        elif tag in ('td', 'th') and self.cell is not None:
            self.row.append(''.join(self.cell).strip())
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            self.table['rows'].append(self.row)
            self.row = None
        elif tag == 'table' and self.table is not None:
            if len(self.table['rows']) > 1:
                self.tables.append(self.table)
            self.table = None


def export_pdf(report, output=None):
    report = Path(report).resolve()
    output = Path(output) if output else report.with_suffix('.pdf')
    content = ReportContent()
    content.feed(report.read_text())
    if not content.figures and not content.tables:
        raise ValueError('Report has no charts or populated tables')
    with PdfPages(output, metadata={'Title': report.stem + ' — charts and tables'}) as pdf:
        for item in content.tables:
            header, *rows = item['rows']
            # Fixed row blocks keep full tables legible instead of shrinking to one page.
            for start in range(0, len(rows), 8):
                block = rows[start:start + 8]
                fig = plt.figure(figsize=(11.69, 8.27))
                fig.text(.05, .94, item['title'], fontsize=15, weight='bold')
                ax = fig.add_axes([.04, .10, .92, .78]); ax.axis('off')
                wrap = lambda value: textwrap.fill(str(value), max(12, int(105 / len(header))))
                table = ax.table(cellText=[[wrap(v) for v in row] for row in block],
                                 colLabels=[wrap(v) for v in header], loc='upper center',
                                 cellLoc='left', colLoc='left')
                table.auto_set_font_size(False); table.set_fontsize(8)
                for (row, col), cell in table.get_celld().items():
                    cell.set_height(.13 if row == 0 else .085)
                    cell.set_edgecolor('#cbd5df')
                    if row == 0:
                        cell.set_facecolor('#dfe8ed'); cell.set_text_props(weight='bold')
                pdf.savefig(fig); plt.close(fig)
        for item in content.figures:
            url = urlparse(item['image'])
            if url.scheme or url.netloc:
                raise ValueError('PDF figures must be local files')
            source = (report.parent / unquote(url.path)).resolve()
            image = plt.imread(source)
            fig = plt.figure(figsize=(11.69, 8.27))
            ax = fig.add_axes([.035, .22, .93, .73]); ax.axis('off')
            ax.imshow(image, aspect='equal')
            caption = textwrap.fill(item['caption'], 125)
            fig.text(.05, .17, caption, fontsize=10, va='top', linespacing=1.5)
            pdf.savefig(fig); plt.close(fig)
    return dict(pdf=str(output.resolve()), charts=len(content.figures), tables=len(content.tables))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    print(export_pdf(args.report, args.output))
