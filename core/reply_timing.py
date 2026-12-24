"""Apply one delay per outgoing fragment, measured on the same clock."""


async def wait_for_fragment(host, runtime, trigger, fragment, mode, generation_started=None):
    clock = host.time_service
    scale = getattr(runtime, "last_delay_scale", 1.0)
    start = clock.time()
    if generation_started is not None:
        target = host.pacer.calculate_typing_delay(
            fragment, mode=mode, is_first_burst=True, delay_scale=scale)
        delay = max(0.0, target - max(0.0, start - generation_started))
        stage = "first"
    else:
        room = host.vibe_analyzer.get_telemetrics(runtime.session_key, current_time=start)
        delay = max(0.0, host.pacer.calculate_inter_burst_delay(
            mode=mode, fragment_text=fragment, mpm=room.mpm, delay_scale=scale))
        stage = "tail"
    await clock.sleep(delay)
    if trigger is not None:
        waits = trigger.metadata.setdefault("fragment_waits", [])
        if len(waits) < 16:
            waits.append({"stage": stage, "planned_ms": round(delay * 1000),
                          "elapsed_ms": round(max(0.0, clock.time() - start) * 1000)})
