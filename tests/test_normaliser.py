# Module name: tests/test_normaliser.py
# Author: (wattleflow@outlook.com)
# Copyright: © 2026 WattleFlow. All rights reserved.
# License: Apache 2 Licence
#
#   PYTHONPATH=src:../core/src python -m unittest tests.test_normaliser -v
"""SyRS-HLP-helpers UC12 (`NameNormaliser`) and UC13 (the suffix rule of `Normaliser.name`)."""

import unittest

from wattleflow.helpers.normaliser import (
    NameNormaliser,
    Normaliser,
    NormaliserFormatSpec,
)


class NameNormaliserTest(unittest.TestCase):
    """UC12: a file name kept as stem and suffix; each method derives one kind of name."""

    def test_k1_the_original_name_keeps_every_dot(self) -> None:
        self.assertEqual(
            NameNormaliser("D.1 - PDA_2023-482708.pdf").original(".txt"),
            "D.1 - PDA_2023-482708.txt",
        )

    def test_k2_a_path_gives_its_last_part_and_last_suffix(self) -> None:
        name = NameNormaliser("/a/b/E.2.1 - A. Initial referal.pdf")
        self.assertEqual(name.stem, "E.2.1 - A. Initial referal")
        self.assertEqual(name.suffix, ".pdf")

    def test_k3_an_explicit_suffix_is_never_guessed(self) -> None:
        self.assertEqual(
            NameNormaliser("D.1 - PDA", suffix="").original(".txt"), "D.1 - PDA.txt"
        )

    def test_k4_normalised_is_ascii_lower_case_with_iso_dates(self) -> None:
        name = NameNormaliser("C1 - Response (Decision-maker, 3 December 2025).pdf")
        self.assertEqual(
            name.normalised(".TXT", max_len=120),
            "c1-response-decision-maker-2025-12-03.txt",
        )

    def test_k5_normalised_reads_a_dotted_stem_as_one_name(self) -> None:
        self.assertEqual(
            NameNormaliser("D.1 - PDA_2023.pdf").normalised(".txt"), "d-1-pda-2023.txt"
        )

    def test_the_original_suffix_is_used_when_none_is_given(self) -> None:
        self.assertEqual(NameNormaliser("Report.PDF").original(), "Report.PDF")


class NormaliserNameTest(unittest.TestCase):
    """UC13: a dot starts a suffix only when what follows looks like one."""

    def test_k6_a_dotted_stem_is_normalised_whole(self) -> None:
        self.assertEqual(Normaliser("D.1 - PDA_2023").name(), "d-1-pda-2023")

    def test_k7_a_sentence_after_a_dot_is_not_a_suffix(self) -> None:
        self.assertEqual(
            Normaliser("E.2.1 - A. Initial referal").name(max_len=120),
            "e-2-1-a-initial-referal",
        )

    def test_k8_a_real_suffix_is_kept_in_lower_case(self) -> None:
        self.assertEqual(
            Normaliser("Report v2.final.PDF").name(), "report-v2-final.pdf"
        )

    def test_k9_only_the_last_suffix_is_kept(self) -> None:
        self.assertEqual(Normaliser("archive.tar.gz").name(), "archive-tar.gz")

    def test_k10_the_format_spec_uses_the_same_rule(self) -> None:
        self.assertEqual(
            format(NormaliserFormatSpec("D.1 - PDA_2023"), "name"), "d-1-pda-2023"
        )

    def test_k11_a_reserved_windows_name_is_marked(self) -> None:
        self.assertEqual(Normaliser("con").slug(), "con_")


if __name__ == "__main__":
    unittest.main()
