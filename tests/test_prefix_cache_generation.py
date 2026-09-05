import io
import json
import random
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

fake_transformers = types.ModuleType("transformers")
fake_transformers.AutoTokenizer = object
sys.modules.setdefault("transformers", fake_transformers)

from prefix_cache_generation import prefix_cache_generation as gen


class FakeTokenizer:
    pieces = {
        0: "A",
        1: " 0",
        2: " 1",
        3: " X",
    }

    def decode(self, ids, clean_up_tokenization_spaces=False):
        return "".join(self.pieces[i] for i in ids)

    def encode(self, text, add_special_tokens=False):
        ids = []
        i = 0
        by_piece = sorted(self.pieces.items(), key=lambda item: len(item[1]), reverse=True)
        while i < len(text):
            for tid, piece in by_piece:
                if text.startswith(piece, i):
                    ids.append(tid)
                    i += len(piece)
                    break
            else:
                raise AssertionError(f"cannot encode at {i}: {text!r}")
        return ids


PARAMS = {
    "tokenizer": FakeTokenizer(),
    "prefix_pool": [[0, 1], [0, 2]],
    "num_diff_prefix": 2,
    "group_size": 2,
    "num_prompts": 6,
    "bits": 2,
    "bit0_id": 1,
    "bit1_id": 2,
    "tokens": 6,
    "space_ids": [1, 2, 3],
    "filler_id": 3,
}


def collect(workers):
    lines = gen.build_data_lines(seed=7, workers=workers, **PARAMS)
    return [json.loads(line)["question"] for line in lines]


def collect_like_original_script():
    rng = random.Random(7)
    rows = []
    for row_index in range(PARAMS["num_prompts"]):
        j = row_index // PARAMS["group_size"]
        i = row_index % PARAMS["group_size"]
        bit_ids = gen.idx_to_bit_ids(
            i,
            bits=PARAMS["bits"],
            bit0_id=PARAMS["bit0_id"],
            bit1_id=PARAMS["bit1_id"],
        )
        if (j // PARAMS["num_diff_prefix"]) % 2 == 0:
            cur_ids = list(PARAMS["prefix_pool"][j % PARAMS["num_diff_prefix"]]) + bit_ids
        else:
            cur_ids = list(PARAMS["prefix_pool"][PARAMS["num_diff_prefix"] - 1 - j % PARAMS["num_diff_prefix"]]) + bit_ids

        remain = max(0, PARAMS["tokens"] - len(gen.encode_ids(PARAMS["tokenizer"], gen.decode_ids(PARAMS["tokenizer"], cur_ids))))
        for _ in range(remain):
            cur_ids.append(PARAMS["space_ids"][rng.randrange(len(PARAMS["space_ids"]))])

        final_ids = gen.fix_to_target_token_len_by_ids(
            PARAMS["tokenizer"],
            cur_ids,
            PARAMS["tokens"],
            add_token_id=PARAMS["space_ids"][0],
        )
        rows.append(gen.decode_ids(PARAMS["tokenizer"], final_ids))
    return rows


def test_model_name_from_path():
    assert gen.model_name_from_path("/models/GLM-5.1-w4a8/") == "GLM-5.1-w4a8"
    assert gen.model_name_from_path("zai-org/GLM-5.1") == "GLM-5.1"
    assert gen.model_name_from_path("/") == "model"

def test_sequential_prefix_index_patterns():
    assert [gen.prefix_index_for_group(i, 3, sequential=True) for i in range(6)] == [0, 1, 2, 0, 1, 2]
    assert [gen.prefix_index_for_group(i, 3, sequential=False) for i in range(6)] == [0, 1, 2, 2, 1, 0]

def test_parallel_generation_matches_single_worker():
    single = collect(workers=1)
    parallel = collect(workers=4)

    assert len(parallel) == 6
    assert parallel == single


def test_parallel_generation_matches_original_single_thread_random_order():
    parallel = [
        json.loads(line)["question"]
        for line in gen.build_data_lines(rng=random.Random(7), workers=4, **PARAMS)
    ]

    assert parallel == collect_like_original_script()


def test_gen_type_controls_jsonl_format():
    ais = json.loads(gen.build_data_line(PARAMS["tokenizer"], [0, 1], 4, [1], 1, gen_type="ais_bench"))
    vllm = json.loads(gen.build_data_line(PARAMS["tokenizer"], [0, 1], 4, [1], 1, gen_type="vllm_bench"))
    batch_vllm = json.loads(next(gen.build_data_lines(seed=7, workers=1, gen_type="vllm_bench", **PARAMS)))

    assert ais == {"question": "A 0 0 0", "answer": ""}
    assert vllm == {"prompt": "A 0 0 0"}
    assert set(batch_vllm) == {"prompt"}


def test_progress_output_uses_compact_number_format():
    old_stderr = gen.sys.stderr
    old_time = gen.time.time
    buf = io.StringIO()
    gen.sys.stderr = buf
    gen.time.time = lambda: 100.0
    try:
        gen.print_progress("测试", 1, 2, 90.0, "row")
    finally:
        gen.sys.stderr = old_stderr
        gen.time.time = old_time

    output = buf.getvalue()
    assert "耗时=10.0s" in output
    assert "剩余=10.0s" in output
    assert "速度=0.10 row/s" in output
    assert "耗时= " not in output
    assert "剩余= " not in output
    assert "速度= " not in output

def test_load_tokenizer_falls_back_to_local_tokenizer_json(tmp_path):
    tokenizer_file = tmp_path / "tokenizer.json"
    tokenizer_file.write_text("{}", encoding="utf-8")

    class BrokenAutoTokenizer:
        @classmethod
        def from_pretrained(cls, *args, **kwargs):
            raise ValueError("unsupported tokenizer configuration")

    class FakeTokenizersBackend:
        @classmethod
        def from_pretrained(cls, tokenizer_dir, **kwargs):
            instance = cls()
            instance.tokenizer_dir = tokenizer_dir
            instance.kwargs = kwargs
            return instance

    old_auto = fake_transformers.AutoTokenizer
    old_backend = getattr(fake_transformers, "TokenizersBackend", None)
    fake_transformers.AutoTokenizer = BrokenAutoTokenizer
    fake_transformers.TokenizersBackend = FakeTokenizersBackend
    try:
        tokenizer = gen.load_tokenizer(str(tmp_path))
    finally:
        fake_transformers.AutoTokenizer = old_auto
        if old_backend is None:
            del fake_transformers.TokenizersBackend
        else:
            fake_transformers.TokenizersBackend = old_backend

    assert tokenizer.tokenizer_dir == str(tmp_path)
    assert tokenizer.kwargs == {"trust_remote_code": True}


def test_load_tokenizer_reports_all_supported_loading_paths(tmp_path):
    old_backend = getattr(fake_transformers, "TokenizersBackend", None)
    fake_transformers.TokenizersBackend = object
    try:
        try:
            gen.load_tokenizer(str(tmp_path))
        except RuntimeError as exc:
            message = str(exc)
        else:
            raise AssertionError("load_tokenizer should fail without model config or tokenizer.json")
    finally:
        if old_backend is None:
            del fake_transformers.TokenizersBackend
        else:
            fake_transformers.TokenizersBackend = old_backend

    assert "AutoTokenizer" in message
    assert "TokenizersBackend" in message
    assert "tokenizer.json" in message

if __name__ == "__main__":
    test_model_name_from_path()
    test_sequential_prefix_index_patterns()
    test_parallel_generation_matches_single_worker()
    test_parallel_generation_matches_original_single_thread_random_order()
    test_gen_type_controls_jsonl_format()
    test_progress_output_uses_compact_number_format()
