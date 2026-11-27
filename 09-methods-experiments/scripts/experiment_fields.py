"""Parameter vocabulary and comparable representations for evidence checks."""

import json
import re
from decimal import Decimal, InvalidOperation


ALIASES = {
    "learning_rate": ("lr", "learning rate", "default lr", "default learning rate", "学习率"),
    "batch_size": ("batch", "batch size", "default batch size", "批大小", "批量大小"),
    "epochs": ("epoch", "num epochs", "训练轮数", "轮"),
    "steps": ("max steps", "training steps", "训练步数"),
    "weight_decay": ("wd", "weight decay", "权重衰减"),
    "dropout": ("dropout rate", "丢弃率"),
    "momentum": ("动量",),
    "warmup_steps": ("warmup steps", "预热步数"),
    "gradient_accumulation_steps": ("grad accumulation", "梯度累积步数"),
    "max_length": ("max seq length", "sequence length", "最大序列长度"),
    "threshold": ("cutoff", "阈值"),
    "temperature": ("温度",),
    "seed": ("seeds", "random seed", "random state", "manual seed", "default seed", "rng seed", "随机种子", "种子"),
    "repeats": ("num repeats", "n runs", "repetitions", "trials", "independent runs",
                "重复次数", "独立运行次数", "重复运行", "次重复", "重复"),
    "folds": ("n splits", "n folds", "折数", "折交叉验证"),
    "dataset": ("dataset name", "data set", "数据集"),
    "dataset_version": ("data version", "dataset revision", "数据集版本"),
    "split": ("splits", "split ratio", "split ratios", "划分比例", "数据划分"),
    "train_ratio": ("train fraction", "training ratio", "训练比例", "训练集比例"),
    "val_ratio": ("val fraction", "validation ratio", "dev ratio", "验证比例", "验证集比例"),
    "test_ratio": ("test fraction", "测试比例", "测试集比例"),
    "train_size": ("n train", "train count", "train samples", "num train", "训练集数量", "训练集样本数", "训练样本数"),
    "val_size": ("n val", "n dev", "val count", "validation size", "val samples", "验证集数量", "验证集样本数", "验证样本数"),
    "test_size": ("n test", "test count", "test samples", "num test", "测试集数量", "测试集样本数", "测试样本数"),
    "dataset_size": ("n samples", "num samples", "total samples", "sample size", "样本总数", "样本数", "样本量"),
    "split_strategy": ("split method", "划分策略"),
    "optimizer": ("optim", "优化器"),
    "scheduler": ("lr scheduler", "调度器"),
    "model": ("architecture", "arch", "模型"),
    "baseline": ("baselines", "control", "对照", "基线"),
    "ablation": ("ablations", "消融"),
    "metric": ("metrics", "评价指标"),
    "device": ("hardware", "设备", "硬件"),
    "gpu": ("gpu model", "gpu name", "显卡"),
    "gpu_count": ("n gpus", "num gpus", "显卡数量"),
    "cpu": ("cpu model", "处理器"),
    "python_version": ("python", "Python 版本"),
    "torch_version": ("torch", "pytorch", "PyTorch 版本"),
    "cuda_version": ("cuda", "CUDA 版本"),
    "software_version": ("依赖版本", "软件版本"),
    "code_revision": ("commit", "git commit", "代码版本"),
    "command": ("cmd", "run command", "运行命令"),
    "accuracy": ("acc", "准确率"),
    "precision": ("精确率",),
    "recall": ("召回率",),
    "f1": ("f1 score", "F1 分数"),
    "auc": ("auroc",),
}

UNITS = {
    "batch_size": "samples", "epochs": "epochs", "steps": "steps",
    "warmup_steps": "steps", "gradient_accumulation_steps": "steps",
    "max_length": "tokens", "repeats": "runs", "folds": "folds",
    "train_size": "samples", "val_size": "samples", "test_size": "samples",
    "dataset_size": "samples", "gpu_count": "devices",
}
SPLITS = {"train", "training", "val", "validation", "dev", "test"}
GROUPS = {"train", "training", "training_args", "training_config", "config", "settings",
          "params", "hparams", "hyperparameters", "experiment", "runtime", "environment", "env",
          "data", "dataset", "split", "splits", "eval", "evaluation", "test", "metrics",
          "args", "kwargs", "model", "optimizer", "scheduler"}
SENSITIVE = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?token|[\w-]*[_-]token(?![\w-])|password|passwd|secret|"
    r"authorization|credentials?|bearer\s+\S+)"
)
NUMBER = r"[+-]?(?:\d+(?:[,_]\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
COMPOUND_NUMBER = r"(?:\d+\.\d+(?:\.\d+)+|\d+(?:\s*:\s*\d+)+)"


def slug(text):
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text.strip())
    return re.sub(r"[\s-]+", "_", text).strip("_").casefold()


LOOKUP = {slug(alias): name for name, aliases in ALIASES.items() for alias in (name, *aliases)}


def parameter_key(path):
    parts = [slug(part) for part in path]
    if not parts or any(not part or SENSITIVE.search(part) for part in parts):
        return "", ""
    leaf = parts[-1]
    scope = [part for part in parts[:-1] if part not in GROUPS]
    if len(parts) >= 2:
        parent = parts[-2]
        split = {"training": "train", "validation": "val", "dev": "val"}.get(parent, parent)
        if parent in SPLITS and leaf in {"ratio", "fraction", "size", "count", "samples", "n"}:
            kind = "ratio" if leaf in {"ratio", "fraction"} else "size"
            return f"{split}_{kind}", ".".join(p for p in scope if p != parent)
        if parent in {"split", "splits", "ratios", "sizes", "counts"} and leaf in SPLITS:
            split = {"training": "train", "validation": "val", "dev": "val"}.get(leaf, leaf)
            kind = "size" if parent in {"sizes", "counts"} else "ratio"
            return f"{split}_{kind}", ".".join(p for p in scope if p != parent)
        if leaf in {"name", "version", "revision"} and parent in {"dataset", "data"}:
            return ("dataset" if leaf == "name" else "dataset_version"), ".".join(scope)
    if leaf.endswith("_version") and leaf not in LOOKUP:
        return leaf, ".".join(scope)
    return LOOKUP.get(leaf, leaf), ".".join(scope)


def present(value):
    if value is None or (isinstance(value, str) and
                         value.strip().casefold() in {"", "?", "unknown", "n/a", "null", "none", "tbd",
                                                      "nan", "inf", "infinity", "—", "not reported",
                                                      "未知", "未报告", "待确认", "待补充"}):
        return False
    if isinstance(value, (tuple, list)):
        return bool(value) and all(present(item) for item in value)
    return not isinstance(value, dict) or bool(value)


def representation(value, name="", unit=""):
    """Normalize numeric notation and explicit percentage units, preserving ratios and versions."""
    if isinstance(value, list):
        return tuple(representation(item, name, unit) for item in value)
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        string = str(value).strip().strip("`").strip()
        if string.startswith("[") and string.endswith("]"):
            try:
                parsed = json.loads(string)
                if isinstance(parsed, list):
                    return representation(parsed, name, unit)
            except (ValueError, RecursionError):
                pass
        string = re.sub(r"\s*(?:×|\\times)\s*10\s*\^\s*(?:\{\s*)?([+\-−]?\d+)\s*\}?",
                        lambda match: "e" + match[1].replace("−", "-"), string)
        string = string.replace("−", "-")
        if string.casefold() in {"true", "false"}:
            return string.casefold() == "true"
        match = re.fullmatch(rf"({NUMBER})\s*(%|％)?", string)
        if match and not (name.endswith("_version") and not match[2]):
            try:
                number = Decimal(match[1].replace(",", "").replace("_", ""))
                if match[2] or unit.strip().casefold() in {"%", "％", "percent", "百分比"}:
                    sign, digits, exponent = number.as_tuple()
                    number = Decimal((sign, digits, exponent - 2))
                return number
            except InvalidOperation:
                return string
        if re.fullmatch(COMPOUND_NUMBER, string):
            return re.sub(r"\s+", "", string)
        return string
    return value


def same_value(left, right):
    if isinstance(left, tuple) and isinstance(right, tuple):
        return len(left) == len(right) and all(same_value(a, b) for a, b in zip(left, right))
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    return left == right
