"""Synthetic linked inspection date checks, including the lower confirmation."""
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from verify_inspection_dates import HP, verify


def table(dates):
    def cell(*lines):
        ps = ''.join('<hp:p><hp:run><hp:t>' + line.replace('|', '</hp:t></hp:run><hp:run><hp:t>')
                     + '</hp:t></hp:run></hp:p>' for line in lines)
        return '<hp:tc><hp:subList>'+ps+'</hp:subList></hp:tc>'
    rows = ''.join('<hp:tr>'+cell(label)+cell(value)+'</hp:tr>'
                   for label, value in zip(['납품 년월일', '납 품 기 한', '검수| 연월일'], dates))
    return ('<hp:tbl>'+rows+'<hp:tr>'+cell('상기와 같이 검수 하였음.', '', dates[3])
            +'</hp:tr></hp:tbl>')


class InspectionDates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'case.hwpx'
        self.good = ['2031. 2. 3.', '2031-02-03', '2031.02.03.', '2031년 | 2월  3일']
        self.expected = '2031-02-03'

    def write(self, *records):
        with ZipFile(self.path, 'w') as z:
            z.writestr('Contents/section0.xml', '<root xmlns:hp="'+HP[1:-1]+'">'
                       + ''.join(map(table, records)) + '</root>')

    def test_automatic_gate(self):
        from verify_inspection_dates import check_filled_records
        self.write(['2031. . .'] * 3 + ['2031년 월 일'])
        check_filled_records(self.path)
        self.write(self.good)
        check_filled_records(self.path)
        for date_set in [['2031.2.1.', '2031. . .', '2031.2.3.', '2031년 월 일'],
                         self.good[:3] + ['2031년 2월 4일']]:
            self.write(self.good, date_set)
            with self.assertRaises(ValueError):
                check_filled_records(self.path)

    def test_nested_confirmation(self):
        for day in ('03.', '', '04.'):
            cells = ''.join(f'<hp:tc><hp:subList><hp:p><hp:run><hp:t>{v}</hp:t></hp:run></hp:p></hp:subList></hp:tc>'
                            for v in ('2031.', '02.', day))
            nested = '<hp:tbl><hp:tr>'+cells+'</hp:tr></hp:tbl>'
            xml = table(self.good[:3]+['DATE']).replace('<hp:t>DATE</hp:t>', nested)
            with ZipFile(self.path, 'w') as package:
                package.writestr('Contents/section0.xml', '<root xmlns:hp="'+HP[1:-1]+'">'+xml+'</root>')
            if day == '03.':
                self.assertEqual(verify(self.path, [self.expected])['fields_checked'], 4)
            else:
                with self.assertRaises(ValueError):
                    verify(self.path, [self.expected])

    def test_distinct_records(self):
        self.write(self.good, ['2031.2.4.']*4)
        self.assertEqual(verify(self.path, [self.expected, '2031-02-04'])['fields_checked'], 8)
        with self.assertRaises(ValueError):
            verify(self.path, [self.expected])

    def test_each_missing_or_wrong(self):
        for position in range(4):
            for invalid in ('', '2031년    월    일', '2031.02.30.', '2031.2.4.'):
                with self.subTest(position=position, invalid=invalid):
                    values = self.good.copy()
                    values[position] = invalid
                    self.write(values)
                    with self.assertRaises(ValueError):
                        verify(self.path, [self.expected])

    def test_consistent_but_wrong(self):
        self.write(self.good)
        with self.assertRaises(ValueError):
            verify(self.path, ['2031-02-04'])


if __name__ == '__main__':
    unittest.main()
