import os
from pathlib import Path

from huggingface_hub import HfApi


def main():
    token = (
        os.environ.get("HF_TOKEN")
        or os.environ.get("HUGGINGFACEHUB_API_TOKEN")
        or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    )
    if not token:
        raise SystemExit("Missing HF token. Set HF_TOKEN first.")

    space_id = os.environ.get("HF_SPACE_ID")
    if not space_id:
        raise SystemExit("Missing space id. Set HF_SPACE_ID like 'your-name/connectx-agent-arena'.")

    root = Path(__file__).resolve().parent
    api = HfApi(token=token)
    api.create_repo(repo_id=space_id, repo_type="space", space_sdk="docker", exist_ok=True)
    api.upload_folder(
        folder_path=str(root),
        repo_id=space_id,
        repo_type="space",
        ignore_patterns=["__pycache__", "*.pyc"],
    )
    print(f"Uploaded Space to https://huggingface.co/spaces/{space_id}")


if __name__ == "__main__":
    main()
