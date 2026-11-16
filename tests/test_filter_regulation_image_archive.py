import unittest
from collections import Counter

from pipeline.filter_regulation_image_archive import select_new_folders, standard_id


class RegulationImageDedupTests(unittest.TestCase):
    def test_standard_id_normalizes_filename_variants(self):
        self.assertEqual("DLT2544-2022", standard_id("DL_T 2544-2022.pdf"))
        self.assertEqual("DLT1981.3-2020", standard_id("DLT 1981.3-2020 统一潮流控制器"))
        self.assertEqual("GBT12325-2008", standard_id("12325-2008-gbt-e-300.pdf"))
        self.assertEqual("IEC60255-24-2013", standard_id("IEC 60255-24-2013 COMTRADE"))
        self.assertEqual("QGDW10441-2024", standard_id("Q／GDW 10441-2024.pdf"))

    def test_selects_longest_new_folder_and_excludes_existing(self):
        folders = Counter({
            "root/DLT 670-2010 A": 18,
            "root/DLT 670-2010 B": 24,
            "root/GBT 15145-2017 C": 20,
        })
        selected, existing, duplicates, unparsed = select_new_folders(
            folders, {"GBT15145-2017"},
        )
        self.assertEqual(["DLT670-2010"], [row["standard_id"] for row in selected])
        self.assertEqual("root/DLT 670-2010 B", selected[0]["folder"])
        self.assertEqual(["GBT15145-2017"], [row["standard_id"] for row in existing])
        self.assertEqual(1, len(duplicates))
        self.assertEqual([], unparsed)


if __name__ == "__main__":
    unittest.main()
