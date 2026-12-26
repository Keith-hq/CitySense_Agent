"""Run the optional local Qwen planner in a separate process."""

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

MODEL = "Qwen/Qwen2.5-0.5B-Instruct"
REVISION = "7ae557604adf67be50417f59c2c2f167def9a775"


class Planner:
    def __init__(self, model_path, threads):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        torch.set_num_threads(threads)
        torch.set_num_interop_threads(1)
        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(model_path, local_files_only=True, trust_remote_code=False)
        self.model = AutoModelForCausalLM.from_pretrained(
            model_path, local_files_only=True, trust_remote_code=False, use_safetensors=True,
            dtype=torch.float32,
        ).eval()
        labels = [self.tokenizer.encode(str(number), add_special_tokens=False) for number in range(1, 5)]
        if any(len(label) != 1 for label in labels):
            raise ValueError("The numbered choices must each be a single token.")
        self.choice_weight = self.model.get_output_embeddings().weight[[label[0] for label in labels]].detach()

    def choose(self, item: dict) -> dict:
        options = item.get("options")
        if not isinstance(options, list) or not 2 <= len(options) <= 4 or any(not isinstance(text, str) or len(text) > 90 for text in options):
            raise ValueError("options")
        evidence = json.dumps(item["evidence"], ensure_ascii=False)
        labels = "\n".join(f"{number}. {name}" for number, name in enumerate(options, 1))
        prompt = (
            f"城市运行调查类型：{item['category']}。已取得的观测：{evidence}。"
            "为运营人员选择下一项只读核验。优先与事件直接相关的证据；资料不足时选择现场核验。"
            f"候选动作：\n{labels}\n只回答一个编号。"
        )
        text = self.tokenizer.apply_chat_template([{"role": "user", "content": prompt}], tokenize=False, add_generation_prompt=True)
        inputs = self.tokenizer(text, return_tensors="pt")
        count = inputs["input_ids"].shape[-1]
        if count > 8000:
            raise ValueError("token budget")
        with self.torch.inference_mode():
            hidden = self.model.model(**inputs, use_cache=False).last_hidden_state[0, -1]
            scores = self.choice_weight[:len(options)] @ hidden
        return {"index": scores.argmax().item(), "input_tokens": count}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8092)
    parser.add_argument("--threads", type=int, default=3)
    parser.add_argument("--model-path", help="本地模型快照。默认使用已下载的固定版本")
    args = parser.parse_args()
    if not args.model_path:
        windows_data = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share"))
        local_model = windows_data / "CitySense" / "models" / "qwen2.5-0.5b-instruct"
        if (local_model / "model.safetensors").is_file():
            args.model_path = local_model
        else:
            from huggingface_hub import snapshot_download
            args.model_path = snapshot_download(MODEL, revision=REVISION, local_files_only=True)
    planner = Planner(args.model_path, args.threads)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if self.path != "/choose" or not 0 < length <= 8192:
                    raise ValueError("request")
                request = json.loads(self.rfile.read(length))
                response = json.dumps(planner.choose(request)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)
            except (KeyError, ValueError, TypeError):
                self.send_error(400)
            except ConnectionError:
                pass

    print(f"CitySense local planner listening on 127.0.0.1:{args.port}", flush=True)
    HTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
