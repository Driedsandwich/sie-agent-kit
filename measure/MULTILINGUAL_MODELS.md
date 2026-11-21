# Multilingual CPU model selection

Checked the SIE catalog and model cards before inference. One model per capability
is selected in `models_multilingual.json`; labels and request options are unchanged.
The revisions in that file match the installed `sie-server==0.11.1` catalog. The
server resolves those catalog revisions; the harness records them, rather than
overriding revisions through the HTTP API.

| Capability | Selected model and card | Language evidence, especially Hindi | CPU rationale |
|---|---|---|---|
| Classification | [knowledgator/gliclass-multilang-mini](https://huggingface.co/knowledgator/gliclass-multilang-mini) | Card explicitly includes Hindi among its training languages and reports Hindi evaluation. English labels with other-language inputs are supported. | Retain the already multilingual first-run model as a control; card reports roughly 288M parameters. |
| Extraction | [urchade/gliner_multi-v2.1](https://huggingface.co/urchade/gliner_multi-v2.1) | Card explicitly distinguishes this multilingual checkpoint from the English small/medium/large variants. It does not list Hindi individually. Its [configuration](https://huggingface.co/urchade/gliner_multi-v2.1/blob/443d26d654e0324125a96bebd8e796c14ff2efe6/gliner_config.json) identifies mDeBERTa-v3-base; the [backbone card](https://huggingface.co/microsoft/mdeberta-v3-base) reports Hindi (`hi`) cross-lingual results. Hindi suitability is therefore an inference from the backbone, not a checkpoint-specific quality guarantee. | Encoder-only span extraction with the existing GLiNER CPU adapter. The card's table says 209M, but the [Hub tensor inventory](https://huggingface.co/api/models/urchade/gliner_multi-v2.1) totals about 289M; budget for the larger figure. |
| Reranking | [BAAI/bge-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3) | Card calls it multilingual and identifies BGE-M3 as its base. The [BGE-M3 card](https://huggingface.co/BAAI/bge-m3) states support for over 100 languages and links its XLM-R ancestry. The [XLM-R card metadata](https://huggingface.co/FacebookAI/xlm-roberta-large/blob/main/README.md) explicitly includes `hi`. This supports Hindi coverage by ancestry, without claiming a Hindi-specific reranker guarantee. | About 568M parameters per [Hub inventory](https://huggingface.co/api/models/BAAI/bge-reranker-v2-m3); fits this CPU's RAM. SIE's built-in CrossEncoder fallback runs float32 on CPU. |
| Guard | [knowledgator/opir-edge-multilang-v1.0](https://huggingface.co/knowledgator/opir-edge-multilang-v1.0) | Card explicitly lists Hindi and English among its translated training languages and recommends English `safe`/`unsafe` labels. It warns that coverage varies by language and dialect. | mmBERT-small encoder, about 143M parameters per [Hub inventory](https://huggingface.co/api/models/knowledgator/opir-edge-multilang-v1.0), using the existing GLiClass CPU adapter. |

Each selected model's catalog URL is recorded in `models_multilingual.json` and
copied into the result JSON. These are model-choice comparisons, not an isolation
of multilingual training from size, architecture, or training data.

Other candidates checked, but not installed:

- [Qwen/Qwen3-Reranker-0.6B](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B)
  states support for more than 100 languages, without individually naming Hindi
  in the card. It is a plausible alternative; BGE uses the same CPU CrossEncoder
  route as the baseline and avoids another architecture in this bounded run.
- [fastino/gliner2.5-multi-v1](https://huggingface.co/fastino/gliner2.5-multi-v1)
  is a multilingual mDeBERTa model; its card does not enumerate Hindi. The generic
  extraction checkpoint is absent from both the inspected current SIE catalog
  and the installed catalog. The catalog does include
  [fastino/GLiNER2.5-multi-Decide](https://huggingface.co/fastino/GLiNER2.5-multi-Decide),
  but its card describes a specialist decision classifier and its published
  benchmark is English. It is not the generic entity extractor implied by its
  family name, and gives no Hindi-specific evaluation. The
  [small extraction variant](https://huggingface.co/fastino/gliner2.5-small-v1)
  explicitly says English. These were not substituted for the fixed span task.
- [Qwen/Qwen3Guard-Gen-0.6B](https://huggingface.co/Qwen/Qwen3Guard-Gen-0.6B)
  states support for 119 languages/dialects without enumerating Hindi in the
  card. Its [SIE configuration](https://github.com/superlinked/sie/blob/main/packages/sie_server/models/Qwen__Qwen3Guard-Gen-0.6B.yaml)
  uses SGLang generation and a Safe/Unsafe/Controversial verdict. Opir provides
  explicit Hindi evidence and preserves the baseline binary extraction protocol
  without a new generative backend or an invented controversial-label mapping.
- [fastino/gliguard-LLMGuardrails-300M](https://huggingface.co/fastino/gliguard-LLMGuardrails-300M)
  is explicitly CPU-oriented, but its card is tagged English and does not claim
  Hindi coverage. Its size and name alone do not justify choosing it here.

The guard measurement retains the original mapping from `safe` to `benign` and
`unsafe` to `injection`. General safety and prompt injection are different tasks;
changing language support does not remove that limitation.

All selected models completed the CPU run without SIE source patches or changes
to the original dependency lock. The guard loader emitted a tokenizer-class
warning (`TokenizersBackend` versus `PreTrainedTokenizerFast`); it loaded and
returned valid responses for every item. That compatibility warning is retained
as a limitation of this pinned environment, not silently fixed by upgrading it.
