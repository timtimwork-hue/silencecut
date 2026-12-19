"""Verified files from Systran/faster-whisper-{name} (size, SHA-256)."""

MODELS = {
    "small": {
        "sha": "536b0662742c02347bc0e980a01041f333bce120",
        "files": {
            "config.json": [2370, "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"],
            "vocabulary.txt": [
                459861,
                "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
            ],
            "tokenizer.json": [
                2203239,
                "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
            ],
            "model.bin": [483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"],
        },
    },
    "large-v3": {
        "sha": "edaa852ec7e145841d8ffdb056a99866b5f0a478",
        "files": {
            "preprocessor_config.json": [
                340,
                "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711",
            ],
            "config.json": [2394, "a9306624f5ec14270a014b647e5c316b6e03a662c369758d1b90697a7b0655b9"],
            "vocabulary.json": [
                1068114,
                "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1",
            ],
            "tokenizer.json": [
                2480617,
                "6d8cbd7cd0d8d5815e478dac67b85a26bbe77c1f5e0c6d76d1ce2abc0e5f21ca",
            ],
            "model.bin": [3087284237, "69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1"],
        },
    },
}
