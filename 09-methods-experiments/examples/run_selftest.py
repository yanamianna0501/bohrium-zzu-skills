"""Run the offline regression suite using synthetic experiment materials."""

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.dont_write_bytecode = True
EXAMPLES = Path(__file__).resolve().parent
SCRIPTS = EXAMPLES.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(EXAMPLES))

import extract_experiment_facts as extractor
from make_materials import prepare_materials
from verify_methods_draft import load_json, verify


def remove_directory(directory):
    for child in directory.iterdir():
        child.unlink()
    directory.rmdir()


class MethodsSkillTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials = EXAMPLES.parent / f".materials-selftest-{uuid4().hex}"
        prepare_materials(cls.materials)
        cls.addClassCleanup(remove_directory, cls.materials)
        cls.inventory = extractor.fact_inventory(cls.materials)
        cls.case = json.loads((cls.materials / "case.json").read_text(encoding="utf-8"))
        cls.result = json.loads((EXAMPLES / "example_result.json").read_text(encoding="utf-8"))
        cls.draft = (EXAMPLES / "example_draft.md").read_text(encoding="utf-8")

    def audit(self, draft=None, result=None, inventory=None):
        return verify(self.draft if draft is None else draft, self.case,
                      self.result if result is None else result,
                      self.inventory if inventory is None else inventory)

    def test_multifile_anchored_extraction(self):
        self.assertEqual(self.inventory["sources"], ["config.yaml", "run.log", "train.py"])
        index = {(fact["source_file"], fact["line_no"], fact["name"]): fact["value"]
                 for fact in self.inventory["facts"]}
        expected = {
            ("config.yaml", 5, "train_size"): 80,
            ("config.yaml", 8, "learning_rate"): 0.001,
            ("train.py", 17, "learning_rate"): 0.001,
            ("train.py", 19, "seed"): 17,
            ("run.log", 2, "learning_rate"): 0.0005,
            ("run.log", 3, "seed"): 17,
            ("run.log", 4, "dataset_version"): "demo-v1",
            ("run.log", 5, "device"): "CPU",
            ("run.log", 5, "python_version"): "3.12.9",
        }
        for key, value in expected.items():
            with self.subTest(key=key):
                self.assertEqual(index.get(key), value)

    def test_config_log_conflict_keeps_default_and_observed(self):
        self.assertEqual([conflict["name"] for conflict in self.inventory["conflicts"]], ["learning_rate"])
        values = {(f["source_kind"], f["value"]) for f in self.inventory["conflicts"][0]["evidence"]}
        self.assertIn(("config", 0.001), values)
        self.assertIn(("observed", 0.0005), values)
        self.assertIn(("code_default", 0.001), values)

    def test_other_formats_and_standard_library_fallback(self):
        issues = []
        with patch.object(extractor, "tomllib", None):
            toml = list(extractor.config_entries("[train]\nlr = 5e-4\nseeds = [17, 21]\n", ".toml", issues))
        self.assertEqual(toml, [(("train", "lr"), 0.0005, 2, "config"),
                                (("train", "seeds"), [17, 21], 3, "config")])
        ini = list(extractor.config_entries("[data]\ntrain_ratio = 80% ; comment\n", ".ini", issues))
        self.assertEqual(ini, [(("data", "train_ratio"), "80%", 2, "config")])
        config = list(extractor.config_entries('{\n  "train": {\n    "seed": 17, "lr": 5e-4\n  }\n}', ".json", issues))
        self.assertEqual(config, [(("train", "seed"), 17, 3, "config"), (("train", "lr"), 0.0005, 3, "config")])
        csv = list(extractor.csv_entries('run_id,parameter,value,unit\nA,train_ratio,80,%\nA,seed,17,\n'))
        self.assertEqual(csv, [(("run_A", "train_ratio"), "80%", 2, "observed"), (("run_A", "seed"), 17, 3, "observed")])
        shell = list(extractor.prose_entries("python train.py \\\n  --seed 17 --lr=5e-4\n", ".sh"))
        self.assertIn((("seed",), 17, 1, "command"), shell)
        self.assertIn((("lr",), 0.0005, 1, "command"), shell)
        doc = list(extractor.prose_entries("| 数据集版本 | demo-v1 |\n", ".md"))
        self.assertIn((("数据集版本",), "demo-v1", 1, "documentation"), doc)
        code = list(extractor.python_entries("SEED = 17\nimport random\nrandom.seed(21)\n"))
        self.assertIn((("SEED",), 17, 1, "code"), code)
        self.assertIn((("seed",), 21, 3, "code"), code)
        self.assertEqual(issues, [])

    def test_scoped_values_do_not_raise_cross_variant_conflicts(self):
        materials = [
            ("variants.json", ".json", '{"model_a": {"lr": 0.01}, "model_b": {"lr": 0.02}}'),
            ("run.csv", ".csv", "run_id,learning_rate,epoch,accuracy\nA,0.01,1,0.5\nB,0.02,2,0.6\n"),
        ]
        with patch.object(extractor, "read_sources", return_value=iter(materials)):
            inventory = extractor.fact_inventory(self.materials)
        self.assertEqual(inventory["conflicts"], [])
        facts = [(fact["name"], fact["scope"]) for fact in inventory["facts"]]
        self.assertEqual(facts, [("learning_rate", "model_a"), ("learning_rate", "model_b"),
                                 ("learning_rate", "run_a"), ("learning_rate", "run_b")])

    def test_sample_draft_and_result_pass(self):
        report = self.audit()
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["verified_source_rows"], len(self.result["parameter_sources"]))
        self.assertEqual(report["warnings"], [])

    def test_unsupported_hyperparameter_count_repeat_and_seed(self):
        replacements = [
            ("本次运行学习率为 0.0005", "本次运行学习率为 0.0007", "learning_rate"),
            ("训练集样本数为 80", "训练集样本数为 99", "train_size"),
            ("独立运行次数为 1", "独立运行次数为 4", "repeats"),
            ("独立运行次数为 1", "独立运行次数为三次", "repeats"),
            ("随机种子 17", "随机种子 [999]", "seed"),
        ]
        for old, new, expected in replacements:
            with self.subTest(claim=new):
                report = self.audit(self.draft.replace(old, new))
                self.assertEqual(report["status"], "failed")
                self.assertTrue(any(error["code"] == "unsupported_number" and error["parameter"] == expected
                                    for error in report["errors"]), report)

    def test_reject_configuration_value_as_observed(self):
        report = self.audit(self.draft.replace("本次运行学习率为 0.0005", "本次运行学习率为 1e-3"))
        self.assertIn("configured_value_claimed_as_observed", {error["code"] for error in report["errors"]}, report)

    def test_verify_ratio_and_scientific_notation(self):
        materials = [("split.json", ".json", '{\n  "train_ratio": 0.8\n}\n')]
        with patch.object(extractor, "read_sources", return_value=iter(materials)):
            other = extractor.fact_inventory(self.materials)
        inventory = dict(self.inventory, facts=self.inventory["facts"] + other["facts"])
        draft = self.draft.replace("本次运行学习率为 0.0005", "本次运行学习率为 5 × 10^{−4}")
        draft = draft.replace("测试集样本数为 20。", "测试集样本数为 20。训练集比例为 80%。")
        draft = draft.replace("## 待作者确认缺口清单",
                              "| train_ratio | 80% | % | 训练集 | split.json:L2 |\n\n## 待作者确认缺口清单")
        report = self.audit(draft, inventory=inventory)
        self.assertEqual(report["status"], "passed", report)
        report = self.audit(draft.replace("训练集比例为 80%", "训练集比例为 82%"), inventory=inventory)
        self.assertIn("unsupported_number", {error["code"] for error in report["errors"]}, report)

    def test_verify_source_rows_against_original_material(self):
        for old, new, code in [
            ("本次训练 | run.log:L3", "本次训练 | run.log:L4", "source_mismatch"),
            ("epochs | 4 | epochs", "epochs | 4 | samples", "source_mismatch"),
            ("epochs | 4 | epochs", "epochs | 4 | ", "source_row_fields"),
        ]:
            with self.subTest(code=code, change=new):
                report = self.audit(self.draft.replace(old, new, 1))
                self.assertIn(code, {error["code"] for error in report["errors"]})

    def test_gaps_and_six_elements(self):
        self.assertTrue({"learning_rate", "baseline"} <= {gap["item"] for gap in self.inventory["gaps"]})
        report = self.audit(self.draft.partition("## 待作者确认缺口清单")[0])
        self.assertIn("gap_list_missing", {error["code"] for error in report["errors"]})
        report = self.audit(self.draft.replace("## 对照实验", "## 未分类内容"))
        self.assertIn({"code": "section_missing_or_empty", "section": "controls"}, report["errors"])

    def test_missing_and_broken_materials_degrade(self):
        inventory = extractor.fact_inventory(self.materials / "absent")
        self.assertEqual(inventory["status"], "undetermined")
        self.assertEqual(inventory["facts"], [])
        self.assertTrue({"materials", "dataset_version", "command"} <= {gap["item"] for gap in inventory["gaps"]})
        materials = [("broken.json", ".json", '{"unclosed":'),
                     ("config.yaml", ".yaml", "seed: 17\n")]
        with patch.object(extractor, "read_sources", return_value=iter(materials)):
            inventory = extractor.fact_inventory(self.materials)
        self.assertEqual(inventory["status"], "partial")
        self.assertEqual(inventory["facts"][0]["value"], 17)
        self.assertEqual(inventory["issues"][0]["source_file"], "broken.json")

    def test_case_and_nested_output_contract(self):
        result = copy.deepcopy(self.result)
        result["case_id"] = "different-case"
        result["parameter_sources"][0].pop("line_no")
        result["draft_path"] = 123
        result.pop("status_reason")
        errors = self.audit(result=result)["errors"]
        self.assertIn({"code": "case_id_mismatch"}, errors)
        self.assertIn({"code": "contract_field_missing", "field": "parameter_sources.0.line_no"}, errors)
        self.assertIn({"code": "contract_field_missing", "field": "status_reason"}, errors)
        self.assertIn({"code": "contract_type", "field": "draft_path", "expected": "string"}, errors)

    def test_result_evidence_and_status_are_verified(self):
        for key, value, code in [
            ("status", "success", "result_success_with_unresolved_evidence"),
            ("status", "finished", "result_status_invalid"),
            ("status_reason", " ", "result_status_reason_missing"),
            ("parameter_sources", [], "result_parameter_sources_empty"),
        ]:
            with self.subTest(key=key, value=value):
                result = dict(self.result, **{key: value})
                self.assertIn(code, {error["code"] for error in self.audit(result=result)["errors"]})
        result = copy.deepcopy(self.result)
        result["parameter_sources"][1].update(source_file="config.yaml", line_no=8)
        self.assertIn({"code": "result_source_mismatch", "field": "parameter_sources.1"},
                      self.audit(result=result)["errors"])

    def test_empty_input_requires_undetermined(self):
        inventory = extractor.fact_inventory(self.materials / "absent")
        draft = "\n".join([
            "## 方法步骤", "未获得方法材料。", "## 实验设置", "未获得运行条件。",
            "## 参数与来源", "未报告。", "## 数据集与划分", "未报告。",
            "## 对照实验", "没有对照记录。", "## 可复现性与限制条件", "缺少入口脚本，无法复跑。",
            "## 参数来源表", "| 参数名 | 参数值 | 单位 | 作用对象 | 来源位置/文件行号 |",
            "| --- | --- | --- | --- | --- |", "## 待作者确认缺口清单", "- 补充原始材料。",
        ])
        result = dict(self.result, status="undetermined", status_reason="材料目录缺失。",
                      gaps=[{"item": "materials"}], parameter_sources=[])
        report = self.audit(draft, result=result, inventory=inventory)
        self.assertEqual(report["status"], "passed", report)
        report = self.audit(draft, result=dict(result, status="partial"), inventory=inventory)
        self.assertIn("result_partial_without_materials", {error["code"] for error in report["errors"]})

    def test_inline_anchors_and_section_placeholders(self):
        for old, new, code in [
            ("train.py:L22", "train.py:L2000", "inline_source_mismatch"),
            ("训练轮数为 4", "训练轮数为 4（config.yaml:L8）", "unsupported_number"),
            ("| --- | --- | --- | --- | --- |", "", "source_table_separator"),
            ("## 对照实验\n\n材料只描述该训练流程，未报告对照模型或消融运行，现有结果无法推断各设计选择的相对贡献。",
             "## 对照实验\n<!-- placeholders -->\n- TODO", "section_missing_or_empty"),
            ("- 确认是否另设验证集", "- 无\n- 确认是否另设验证集", "gap_list_conflicts_with_evidence"),
            ("随机种子 17", "随机种子 −17", "unsupported_number"),
            ("数据集为 SyntheticSignals", "数据集为 FabricatedSignals", "unsupported_named_value"),
        ]:
            with self.subTest(change=new):
                draft = self.draft.replace(old, new, 1)
                self.assertNotEqual(self.draft, draft)
                report = self.audit(draft)
                self.assertIn(code, {error["code"] for error in report["errors"]}, report)

    def test_contract_types_and_schema_constraints(self):
        case = dict(self.case, output_contract={
            "type": "object",
            "required": ["status", "setting"],
            "properties": {"status": {"enum": ["success"]}, "setting": {"type": ["integer", "null"]},
                           "optional": {"type": "boolean"}},
        })
        result = dict(self.result, setting=True)
        errors = verify(self.draft, case, result, self.inventory)["errors"]
        self.assertEqual(errors, [{"code": "contract_enum", "field": "status"},
                                  {"code": "contract_type", "field": "setting", "expected": ["integer", "null"]}])
        case["output_contract"] = {"draft_path": "integer"}
        self.assertIn({"code": "contract_type", "field": "draft_path", "expected": "integer"},
                      verify(self.draft, case, result, self.inventory)["errors"])
        case["output_contract"] = {"type": "object", "required": ["case_id"],
                                   "properties": {"case_id": {"type": "string"}}, "additionalProperties": False}
        self.assertIn({"code": "contract_additional_field", "field": "status"},
                      verify(self.draft, case, result, self.inventory)["errors"])

    def test_log_context_and_same_file_conflicts(self):
        materials = [("mixed.log", ".log",
                      "run_id=A phase=train lr=0.01\nrun_id=B phase=train lr=0.02\n"
                      "run_id=A phase=eval lr=0.03\nrun_id=A phase=train lr=0.04\n"
                      "run_id=C Namespace(lr=0.05, seed=17)\n")]
        with patch.object(extractor, "read_sources", return_value=iter(materials)):
            inventory = extractor.fact_inventory(self.materials)
        self.assertEqual([(conflict["name"], conflict["scope"]) for conflict in inventory["conflicts"]],
                         [("learning_rate", "run_a.phase_train")])
        facts = [fact for fact in inventory["facts"] if fact["name"] in {"learning_rate", "seed"}]
        self.assertEqual([(fact["scope"], fact["value"], fact["source_kind"]) for fact in facts], [
            ("run_a.phase_train", 0.01, "observed"), ("run_b.phase_train", 0.02, "observed"),
            ("run_a.phase_eval", 0.03, "observed"), ("run_a.phase_train", 0.04, "observed"),
            ("run_c", 0.05, "config"), ("run_c", 17, "config"),
        ])

    def test_prose_cannot_claim_another_runs_value_or_treat_defaults_as_actual(self):
        materials = [("mixed.log", ".log", "run_id=A lr=0.0005\nrun_id=B Namespace(lr=0.0007)\n")]
        with patch.object(extractor, "read_sources", return_value=iter(materials)):
            other = extractor.fact_inventory(self.materials)
        inventory = dict(self.inventory, facts=self.inventory["facts"] + other["facts"])
        draft = self.draft.replace("## 待作者确认缺口清单",
                                   "| run_a.learning_rate | 0.0005 | — | run_a | mixed.log:L1 |\n"
                                   "| run_b.learning_rate | 0.0007 | — | run_b | mixed.log:L2 |\n\n"
                                   "## 待作者确认缺口清单")
        # Remove the unscoped learning-rate claim to focus on an explicit run.
        draft = draft.replace("计划配置的学习率为 1e-3。日志记录本次运行学习率为 0.0005，运行命令也显式传入同一值。",
                              "run A 实际学习率为 0.0005。")
        draft = draft.replace("--learning-rate 0.0005 ", "")
        report = self.audit(draft, inventory=inventory)
        self.assertEqual(report["status"], "passed", report)
        for replacement, code in [("run A 实际学习率为 0.0007", "unsupported_number"),
                                  ("run Z 实际学习率为 0.0005", "unsupported_number"),
                                  ("run B 实际学习率为 0.0007", "configured_value_claimed_as_observed")]:
            report = self.audit(draft.replace("run A 实际学习率为 0.0005", replacement), inventory=inventory)
            self.assertIn(code, {error["code"] for error in report["errors"]}, report)

    def test_cli_excludes_artifacts_even_by_alternate_name(self):
        root = EXAMPLES / f".selftest-{uuid4().hex}"
        root.mkdir()
        try:
            for material in self.materials.iterdir():
                shutil.copyfile(material, root / material.name)
            case = root / "envelope.json"
            case.write_text(json.dumps(dict(self.case, seed=919)), encoding="utf-8")
            result = root / "answer.json"
            result.write_text(json.dumps(dict(self.result, seed=919)), encoding="utf-8")
            draft = root / "draft.md"
            draft.write_text(self.draft.replace("随机种子 17", "随机种子 919").replace(
                "## 待作者确认缺口清单",
                "| seed | 919 | — | 伪证据 | draft.md:L1 |\n\n## 待作者确认缺口清单"),
                encoding="utf-8")
            draft.write_text("seed: 919\n" + draft.read_text(encoding="utf-8"), encoding="utf-8")
            report = root / "report.json"
            report.write_text('{"seed":919}', encoding="utf-8")
            os.link(draft, root / "draft-alias.md")
            inventory = extractor.fact_inventory(root, (case, result, draft, report))
            self.assertEqual(inventory["sources"], self.inventory["sources"])
            proc = subprocess.run([sys.executable, str(SCRIPTS / "verify_methods_draft.py"),
                                   "--draft", str(draft), "--case", str(case), "--result", str(result),
                                   "--input-dir", str(root), "--output", str(report)], timeout=20)
            self.assertEqual(proc.returncode, 1)
            errors = json.loads(report.read_text(encoding="utf-8"))["errors"]
            self.assertIn("source_mismatch", {error["code"] for error in errors})
        finally:
            # Only files created by this test live in the unique directory.
            for path in root.iterdir():
                path.unlink()
            root.rmdir()

    def test_edge_cases_fail_cleanly(self):
        materials = [("config.json", ".json", '{"lr":\n0.01, "seed":[17,"unknown"]}')]
        with patch.object(extractor, "read_sources", return_value=iter(materials)):
            inventory = extractor.fact_inventory(self.materials)
        self.assertEqual([(f["name"], f["line_no"]) for f in inventory["facts"]], [("learning_rate", 2)])
        draft = self.draft.replace("1e-3 |", "1e" + "9" * 40 + " |", 1)
        self.assertIn("source_mismatch", {error["code"] for error in self.audit(draft)["errors"]})
        with patch.object(extractor, "is_link", return_value=True):
            self.assertEqual(extractor.fact_inventory(self.materials)["status"], "undetermined")
        for payload in ('{"a":1,"a":2}', '{"a":NaN}', '{"a":1e999}'):
            with self.subTest(payload=payload), patch.object(Path, "read_text", return_value=payload):
                with self.assertRaises(ValueError):
                    load_json(self.materials / "case.json")

    def test_seed_list_matches_one_record(self):
        materials = [("seeds.json", ".json", '{"seeds":[17,21]}')]
        with patch.object(extractor, "read_sources", return_value=iter(materials)):
            other = extractor.fact_inventory(self.materials)
        inventory = dict(self.inventory, facts=self.inventory["facts"] + other["facts"])
        draft = self.draft.replace("随机种子 17", "随机种子 [17, 21]").replace(
            "## 待作者确认缺口清单",
            "| seed | [17, 21] | — | 计划种子 | seeds.json:L1 |\n\n## 待作者确认缺口清单")
        report = self.audit(draft, inventory=inventory)
        self.assertEqual(report["status"], "passed", report)
        report = self.audit(draft.replace("随机种子 [17, 21]", "随机种子 [21, 17]"), inventory=inventory)
        self.assertIn("unsupported_number", {error["code"] for error in report["errors"]})

    def test_documented_cli(self):
        checks = [
            ("extract_experiment_facts.py", "partial", []),
            ("verify_methods_draft.py", "passed", ["--case", str(self.materials / "case.json"),
                                                     "--draft", str(EXAMPLES / "example_draft.md"),
                                                     "--result", str(EXAMPLES / "example_result.json")]),
        ]
        for script, status, args in checks:
            with self.subTest(script=script):
                proc = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / script),
                                       "--input-dir", str(self.materials), *args],
                                      capture_output=True, encoding="utf-8", timeout=20, check=True)
                self.assertEqual(json.loads(proc.stdout)["status"], status)


if __name__ == "__main__":
    unittest.main(verbosity=2)
