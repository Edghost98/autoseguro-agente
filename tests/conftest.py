import sys
from pathlib import Path

# Permite usar a logica real da API de cotacao nos testes, sem subir o servico.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "quote-service"))
