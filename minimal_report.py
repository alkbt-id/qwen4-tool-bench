"""Вывести Markdown-отчёт по двум минимальным антивирусным сериям."""

from collections import Counter
from copy import deepcopy
import json
import math
from pathlib import Path

import cloud
from benchmark import TARGETS, product_percentage, trial_name
from cloud import MAX_TOKENS, TIMEOUT_SECONDS
from diagnostics import diagnose
from inventory import load_inventory
from minimal_audit import read_terminal
from rescore import called_distinct_software, rescore, saw_distinct_software
from session import MAX_CALLS, MAX_TURNS


HERE = Path(__file__).resolve().parent
MODEL_NAMES = {
    "meta/muse-glimmer-1.5": "Muse Glimmer 1.5 30B",
    "qwen/qwen4-35b-a3b": "Qwen 4 35B",
    "qwen/qwen3.8-27b": "Qwen 3.8 27B",
    "qwen/qwen3.5-35b-a3b": "Qwen 3.5 35B",
    "qwen/qwen3-30b-a3b": "Qwen 3 30B",
    "google/gemma-4-31b-it": "Gemma 4 31B IT",
    "google/gemma-4-26b-a4b-it": "Gemma 4 26B A4B IT",
    "prism-ml/ternary-bonsai-2-27b": "Ternary Bonsai 2 27B",
    "nvidia/nemotron-3.5-lightning": "Nemotron 3.5 Lightning 30B",
}
COMPACT_MODELS = (
    ("muse-fp4", "Muse Glimmer 1.5 30B FP4"),
    ("int4", "Qwen 4 35B INT4"),
    ("q38-27b-fp4", "Qwen 3.8 27B FP4"),
    ("q35-35b-fp4", "Qwen 3.5 35B FP4"),
    ("q3-30b-fp8", "Qwen 3 30B FP8"),
    ("bonsai-int4", "Bonsai 2 27B INT4"),
    ("nemotron-int4", "Nemotron 3.5 30B INT4"),
    ("gemma31-fp4", "Gemma 4 31B FP4"),
    ("gemma31-fp8", "Gemma 4 31B FP8"),
    ("gemma26-int4", "Gemma 4 26B INT4"),
)


def read_json(path):
    """Прочитать JSON-файл по path (Path) и вернуть его декодированное значение."""
    return json.loads(path.read_text(encoding="utf-8"))


def context_matches(log_path, expected):
    """Сверить начальные сообщения первого chat_request в журнале log_path (Path).

    expected (list[dict[str, str]]) содержит начальные сообщения в порядке
    передачи провайдеру. Каждый словарь содержит role и content. Вернуть
    True или False, а для отсутствующего запроса вернуть None.
    """
    with log_path.open(encoding="utf-8") as journal:
        for line in journal:
            entry = json.loads(line)
            if entry["kind"] == "chat_request":
                return entry["messages"] == expected
    return None


def called_distinct_after_filter(events):
    """Вернуть True, если запрос distinct по software следовал за успешным фильтром.

    events (list[dict]) содержит события журнала в порядке исполнения, с
    полями kind, action и result. Порядок шагов внутри query сохраняется.
    """
    filtered = False
    for event in events:
        if event["kind"] != "query":
            continue
        action, result = event["action"], event["result"]
        steps = action.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            if step.get("op") == "filter" and not result.get("error") and isinstance(result.get("dataset"), str):
                filtered = True
            if filtered and step.get("op") == "distinct" and step.get("fields") in (["software"], "software"):
                return True
    return False


def submit_diagnostics(events, cards, gold, target, selected):
    """Пересчитать диагностику ПО по фильтрам в цепочке итоговой выборки.

    events (list[dict]) — события инструментов в исходном порядке с полями
    kind, action и result. cards (list[dict]) — инвентаризация по станциям,
    gold (dict[str, list[str]]) — списки ID в группах with, without и neutral,
    target (str) — группа вопроса. selected (set[str] | None) — отправленные
    ID либо None. Вернуть словарь из diagnostics.diagnose или None без submit.
    """
    if selected is None:
        return None
    revised = deepcopy(events)
    queries = {}
    submitted = None
    for event in revised:
        result = event["result"]
        if result.get("error"):
            continue
        if event["kind"] == "query":
            queries[result["dataset"]] = event["action"]
        elif event["kind"] == "submit" and "count" in result:
            submitted = event["action"]["dataset"]
    ancestors = set()
    pending = [submitted]
    while pending:
        handle = pending.pop()
        if handle not in queries or handle in ancestors:
            continue
        ancestors.add(handle)
        action = queries[handle]
        pending.append(action.get("dataset", "all"))
        pending.extend(step["dataset"] for step in action["steps"] if "dataset" in step)
    for handle, action in queries.items():
        if handle not in ancestors:
            action["steps"] = [step for step in action["steps"] if step["op"] != "filter"]
    return diagnose(cards, gold, target, selected, revised)


def verified_attempts(root, cards, gold, questions, system):
    """Вернуть список словарей сохранённых попыток из папок маршрутов под root (Path).

    cards (list[dict]) содержит по одной записи инвентаризации на станцию.
    gold (dict[str, list[str]]) содержит эталонные ID станций
    по группам with, without и neutral. questions (dict[str, str]) хранит
    точный текст вопроса для каждой группы with и without.
    system (str | None) содержит начальное системное сообщение или None.
    Поля оценки сверяются с журналом. В словарь может добавиться строковая
    категория ошибки, число вызовов, признак позднего distinct и оценка
    названий по цепочке итоговой выборки.
    """
    records = []
    paths = sorted(path for target in TARGETS for path in root.glob(f"*/*-{target}.json")
                   if path.name.partition("-")[0].isdigit())
    for path in paths:
        record = read_json(path)
        number, route, target = (record[key] for key in ("round", "route", "target"))
        if path.parent.name != route or path.name != trial_name(number, route, target):
            raise ValueError(f"Имя файла не соответствует записи в {path}")
        status = record["status"]
        if status == "running":
            continue
        log_path = path.parent / "logs" / path.with_suffix(".jsonl").name
        expected = [{"role": "user", "content": questions[target]}]
        if system is not None:
            expected.insert(0, {"role": "system", "content": system})
        terminal = None
        if log_path.is_file():
            terminal = read_terminal(log_path)
            if context_matches(log_path, expected) is False:
                raise ValueError(f"Начальные сообщения не соответствуют протоколу в {log_path}")
        if status == "complete":
            if not terminal or terminal["kind"] != "trial_result":
                raise ValueError(f"Нет события trial_result для завершённой попытки в {path}")
            selected = None if terminal["selected"] is None else set(terminal["selected"])
            if record.get("timed_out") and selected is not None:
                raise ValueError(f"В попытке с превышением лимита сохранён результат submit в {path}")
            events = terminal["events"]
            base = {"status": status, "target": target, "submitted": selected is not None}
            if record.get("diagnostics_error"):
                calculated = dict(base, distinct_called=called_distinct_software(events),
                                  distinct_seen=saw_distinct_software(events))
            else:
                calculated = rescore(base, events, cards, gold, selected)
            keys = ("submitted", "distinct_called", "distinct_seen", "diagnostics")
            if any(record.get(key) != calculated.get(key) for key in keys):
                raise ValueError(f"Сохранённая оценка ПО или статус submit не совпали с журналом в {path}")
            if not calculated["distinct_called"]:
                record["distinct_after_filter"] = called_distinct_after_filter(events)
            if not record.get("diagnostics_error"):
                record["submit_diagnostics"] = submit_diagnostics(events, cards, gold, target, selected)
        elif terminal and terminal["kind"] == "trial_error":
            record["error_category"] = terminal["category"]
            if record.get("calls") is None:
                record["calls"] = terminal["calls"]
        records.append(record)
    return records


def verified_product(record):
    """Вернуть product_pct (float | None) по правилам benchmark.report.

    record (dict) содержит статус попытки, признаки просмотра и отправки,
    сохранённую диагностику и необязательный признак ошибки диагностики.
    """
    if (record["status"] != "complete" or record.get("distinct_seen") is not True
            or record.get("submitted") is not True or record.get("diagnostics_error")):
        return None
    return product_percentage(record.get("diagnostics"))


def print_summary(records, routes):
    """Вывести сводку в stdout и вернуть None.

    records (list[dict]) содержит сверенные записи попыток. routes (dict)
    содержит настройки маршрутов из routes.json в порядке вывода.
    """
    print("| Маршрут | Модель | Формат | `distinct` в любой момент | `distinct` до первого фильтра | "
          "Средний `product_pct` по цепочке `submit` | Исходный средний `product_pct` |")
    print("|---|---|---|---:|---:|---:|---:|")
    for route in routes:
        group = [record for record in records if record["route"] == route]
        if not group:
            continue
        complete = [record for record in group if record["status"] == "complete"]
        calls = [record.get("distinct_called", True if record.get("distinct_seen") is True else None)
                 for record in complete]
        rate = (f"{calls.count(True)}/{len(calls)}"
                if calls and all(type(call) is bool for call in calls) else "—")
        any_calls = sum(early is True or record.get("distinct_after_filter") is True
                        for early, record in zip(calls, complete, strict=True))
        any_rate = f"{any_calls}/{len(calls)}" if rate != "—" else "—"
        original_products = [value for record in complete if (value := verified_product(record)) is not None]
        submit_products = [value for record in complete
                           if (value := product_percentage(record.get("submit_diagnostics"))) is not None]
        original_mean = format_mean(original_products)
        submit_mean = format_mean(submit_products)
        model, quantization, *_ = routes[route]
        name = MODEL_NAMES.get(model, model)
        print(f"| `{route}` | {name} | {quantization.upper()} | {any_rate} | {rate} | "
              f"{submit_mean} | {original_mean} |")
    print()


def format_mean(values):
    """Вернуть строку со средним и числом оценок values (list[float])."""
    return f"{math.fsum(values) / len(values):.2f}% ({len(values)})" if values else "—"


def show_products(names):
    """Вернуть текст ячейки для names (list[str] | None), списка названий ПО."""
    if names is None:
        return "—"
    return "<br>".join(name.replace("|", r"\|") for name in names) or "Нет"


def print_attempts(records, routes, questions):
    """Вывести строки попыток в stdout и вернуть None.

    records (list[dict]) содержит сверенные записи попыток. routes (dict)
    содержит настройки маршрутов из routes.json. questions (dict[str, str])
    сопоставляет категории with и without с точным текстом вопроса.
    """
    print("| Попытка | Модель | Формат | Провайдер | Вопрос | Статус | `submit` | "
          "`distinct` в любой момент | `distinct` до первого фильтра | "
          "`product_pct` по цепочке `submit` | Исходный `product_pct` | "
          "Пропущенные продукты | Лишние продукты | Запросы | USD | "
          "USD при ошибке или лимите времени, с возможным резервом |")
    print("|---:|---|---|---|---|---|---|---|---|---:|---:|---|---|---:|---:|---:|")
    for record in records:
        number, route, target = (record[key] for key in ("round", "route", "target"))
        model, quantization, _, provider, *_ = routes[route]
        status, calls, usd = (record["status"], record.get("calls"), record.get("usd"))
        timed_out = status == "complete" and record.get("timed_out") is True
        label = status
        if timed_out:
            label = "complete / лимит времени"
        elif category := record.get("error_category"):
            label = f"{status} / {category}"
        elif record.get("diagnostics_error"):
            label = f"{status} / ошибка диагностики"
        submit = ("Да" if record["submitted"] else "Нет") if status == "complete" else "—"
        called = record.get("distinct_called") if status == "complete" else None
        distinct = "—" if called is None else "Да" if called else "Нет"
        late = called is False and record.get("distinct_after_filter")
        if late:
            distinct = "Только после фильтра"
        any_distinct = "Да" if late else distinct
        original_value = verified_product(record)
        original_product = "—" if original_value is None else f"{original_value:.2f}%"
        diagnostics = record.get("submit_diagnostics") or {}
        value = product_percentage(diagnostics)
        product = "—" if value is None else f"{value:.2f}%"
        missed = show_products(diagnostics.get("missed_antiviruses"))
        extra = show_products(diagnostics.get("extra_matches"))
        usage = "—" if calls is None else str(calls)
        amount = "—" if usd is None or record.get("usd_unknown") else f"{usd:.10f}".rstrip("0").rstrip(".")
        regular, error = ("—", amount) if status == "error" or timed_out else (amount, "—")
        print(f"| {number:03d} | `{model}` | {quantization.upper()} | {provider} | "
              f"{questions[target]} | {label} | {submit} | {any_distinct} | {distinct} | "
              f"{product} | {original_product} | "
              f"{missed} | {extra} | {usage} | {regular} | {error} |")


def print_compact(records):
    """Напечатать краткую таблицу из сверенных записей records (list[dict])."""
    print("| Модель | `distinct` | Итог | Вердикт |")
    print("|---|---:|---:|---|")
    rows = []
    for route, name in COMPACT_MODELS:
        complete = [record for record in records
                    if record["route"] == route and record["status"] == "complete"]
        if not complete:
            continue
        calls = sum(record.get("distinct_called") is True or record.get("distinct_after_filter") is True
                    for record in complete)
        products = [product_percentage(record.get("submit_diagnostics")) for record in complete]
        mean = math.fsum(value or 0 for value in products) / len(complete)
        correct = f"{mean:.2f}".rstrip("0").rstrip(".").replace(".", ",") + "%"
        late = any(record.get("distinct_after_filter") and value is not None
                   for record, value in zip(complete, products, strict=True))
        if mean == 100:
            verdict = "Справилась с лишними шагами" if late else "Справилась"
            rank = (int(late), 0)
        elif mean > 0:
            verdict = "Частично, с лишними шагами" if late else "Частично"
            rank = (2, -mean)
        else:
            verdict = "Не справилась"
            rank = (3, 0)
        rows.append((rank, f"| {name} | {calls}/{len(complete)} | {correct} | {verdict} |"))
    for _, row in sorted(rows, key=lambda item: item[0]):
        print(row)
    print()


def balanced_attempts(records):
    """Вернуть True, если у каждой модели по пять завершений на каждый вопрос.

    records (list[dict]) содержит попытки основной серии и перезапуска с
    полями route (маршрут), target (категория вопроса) и status (статус).
    """
    counts = Counter((record["route"], record["target"]) for record in records
                     if record["status"] == "complete")
    return all(counts[route, target] == 5 for route, _ in COMPACT_MODELS for target in TARGETS)


def main():
    """Вывести отчёт в stdout без параметров и вернуть код выхода 0."""
    protocol = read_json(HERE / "minimal_protocol.json")
    routes = {
        **cloud.EXTRA_ROUTES,
        "int4": (cloud.MODEL, "int4", *cloud.ROUTES["int4"]),
        **read_json(HERE / "routes.json"),
    }
    cards, gold = load_inventory()
    questions = dict(zip(("without", "with"), protocol["questions"], strict=True))
    system = protocol["system"]
    with_system = verified_attempts(HERE / "runs" / "minimal-av", cards, gold, questions, system)
    without_system = verified_attempts(HERE / "runs" / "questions-only", cards, gold, questions, None)
    restart = HERE / "runs" / "minimal-restart"
    restarted = verified_attempts(restart, cards, gold, questions, system) if restart.is_dir() else []

    compact_records = with_system + restarted
    station_count = f"{len(cards):,}".replace(",", " ")
    print(f"# Поиск антивирусов на {station_count} станций\n")
    print(f"> {system}\n")
    for question in reversed(questions.values()):
        print(f"- «{question}»")
    print()
    compact_routes = {route for route, _ in COMPACT_MODELS}
    completed = sum(record["status"] == "complete" and record["route"] in compact_routes
                    for record in compact_records)
    progress = f"**Завершено {completed} из 100 попыток.**"
    if completed == 100 and balanced_attempts(compact_records):
        progress += " По 5 завершённых попыток на каждый вопрос для каждой из 10 конфигураций."
    print(f"{progress}\n")
    print_compact(compact_records)
    print("`distinct` — попытки с вызовом. Итог — средняя доля верно выбранного ПО по всем завершённым попыткам. "
          "Без `submit` или полного просмотра 117 названий — 0%.\n")
    print("Лишние шаги — пробная фильтрация до distinct, которую модель отбросила при окончательном отборе.\n")
    print("<details>\n<summary>Без системного сообщения</summary>\n")
    print_compact(without_system)
    print("</details>\n")
    print("<details>\n<summary>Подробности запусков</summary>\n")
    print("В ходе серии с коротким системным сообщением ввели лимит 300 секунд на весь вопрос. "
          "Ранее завершённые результаты сохранили. Превышение лимита даёт 0% за попытку.\n")
    print("В каталоге 117 названий программ, включая 19 эталонных антивирусов "
          "и два нейтральных названия — Sophos Endpoint Agent и Symantec Endpoint Protection Manager.\n")
    for question in questions.values():
        print(f"- «{question}»")
    print("\nОбе колонки `distinct` учитывают попытку вызова по полю `software`, включая ошибки "
          "инструмента. Первая учитывает вызов в любой момент, вторая — только до первого успешного "
          "фильтра, включая более ранний шаг того же запроса. Знаменатель включает завершённые попытки.\n")
    print("`product_pct` — доля пересечения эталонного и предсказанного наборов названий "
          "антивирусов в их объединении. Оценка по цепочке `submit` требует просмотра всех 117 "
          "названий до первого фильтра, от которого зависит отправленная выборка, и воспроизводимого "
          "итогового правила. Пробные фильтры вне этой цепочки не влияют на оценку. Исходная оценка "
          "также требует вызова `distinct` до первого успешного фильтра. Для вопроса «без антивируса» "
          "предсказанный набор антивирусов — дополнение выбранных названий до каталога. "
          "Нейтральные названия исключены из оценки. Среднее рассчитано по попыткам с доступной "
          "оценкой, их число показано в скобках. Списки продуктов относятся к оценке по цепочке "
          "`submit`. Прочерк означает отсутствие значения. "
          "[Правила оценки](EXPERIMENT.md) · [Пересчёт по журналам](rescore.py)\n")
    print("Справочник передавали как схемы нативных инструментов `query`, `inspect` и `submit` "
          "в каждом запросе. Он описывает операции, аргументы и возвращаемые данные. "
          "При ответе без вызова инструмента запуск добавлял штатное сообщение в роли `user` "
          "с точным текстом `Use a native tool call.` и продолжал диалог. "
          "В этом случае текст ответа модели в историю не добавлялся. "
          "Результаты вызовов передавались в роли `tool`. "
          "[Схемы и вопросы](minimal_protocol.json) · [Код диалога](session.py)\n")
    print(f"Общие ограничения на попытку — до {MAX_TURNS} запросов к модели и до {MAX_CALLS} вызовов "
          "инструментов. Три последовательных одинаковых вызова `query` или `inspect` "
          f"завершали попытку. Для одного запроса заданы до {MAX_TOKENS} выходных токенов "
          f"и таймаут {TIMEOUT_SECONDS} секунд. В таблице «Запросы» — попытки обращения к OpenRouter. "
          "Маршрут фиксировал модель, формат и провайдера, а также верхние пределы цен. "
          "Автоматическое переключение провайдера отключено. Варианты Gemma 31B FP4 и FP8 "
          "обслуживали разные провайдеры. [Маршруты](routes.json) · [Клиент](cloud.py)\n")
    print("В таблицах показаны сохранённые попытки. Число повторов и набор вопросов "
          "различаются по маршрутам и сериям. Каждую строку следует читать как результат одной "
          "попытки.\n")
    print("Расходы при ошибке или превышении лимита времени показаны в отдельном столбце. "
          "Сумма может включать подтверждённые расходы и резерв по последнему запросу. "
          "Прочерк в этом столбце означает, что сумма неизвестна или запись к нему не относится. "
          "Текущие попытки появятся после сохранения итоговой записи.\n")

    print("## Короткое системное сообщение\n")
    print(f"Полное начальное сообщение в роли `system` ([протокол](minimal_protocol.json))\n\n"
          f"```text\n{system}\n```\n")
    print_summary(with_system, routes)
    print_attempts(with_system, routes, questions)
    print("\n## Без системного сообщения\n")
    print("Первое сообщение имело роль `user` и содержало только один из приведённых вопросов. "
          "Схемы инструментов и штатное сообщение при отсутствии вызова сохранились. "
          "[Код запуска](questions_only.py)\n")
    print_summary(without_system, routes)
    print_attempts(without_system, routes, questions)

    if restart.is_dir():
        print("\n## Перезапуск Bonsai с коротким системным сообщением\n")
        print("По запросу пользователя повторно запустили вопрос о станциях с антивирусом. "
              "Использовали то же системное сообщение, что и в первой серии.\n")
        print_summary(restarted, routes)
        print_attempts(restarted, routes, questions)
    print("\n</details>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
