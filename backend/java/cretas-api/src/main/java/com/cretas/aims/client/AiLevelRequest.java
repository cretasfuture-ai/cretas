package com.cretas.aims.client;

import okhttp3.Request;
import org.springframework.http.HttpHeaders;
import org.springframework.web.context.request.RequestContextHolder;
import org.springframework.web.context.request.ServletRequestAttributes;

import java.util.UUID;
import java.util.function.BiConsumer;
import java.util.regex.Pattern;

/** Carries the two selection hints through Java's stream executor. Python resolves the level. */
public final class AiLevelRequest {
    private static final String LEVEL = "X-AI-Level";
    private static final String TURN = "X-AI-Turn-Id";
    private static final String GENERATED_TURN = AiLevelRequest.class.getName() + ".turn";
    private static final Pattern LEVEL_ID = Pattern.compile("[a-z][a-z0-9_-]{0,31}");
    private static final Pattern UUID_TEXT = Pattern.compile("[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}");
    private static final ThreadLocal<AiLevelRequest> STREAM_HINTS = new ThreadLocal<>();

    private final String level;
    private final String turn;

    private AiLevelRequest(String level, String turn) {
        this.level = level;
        this.turn = turn;
    }

    private static AiLevelRequest current() {
        if (RequestContextHolder.getRequestAttributes() instanceof ServletRequestAttributes attributes) {
            var request = attributes.getRequest();
            String level = request.getHeader(LEVEL);
            String turn = request.getHeader(TURN);
            if (turn == null || !UUID_TEXT.matcher(turn).matches()) {
                turn = (String) request.getAttribute(GENERATED_TURN);
                if (turn == null) {
                    turn = UUID.randomUUID().toString();
                    request.setAttribute(GENERATED_TURN, turn);
                }
            }
            return new AiLevelRequest(level != null && !LEVEL_ID.matcher(level).matches() ? "!invalid" : level, turn);
        }
        return STREAM_HINTS.get();
    }

    static void forward(HttpHeaders headers) {
        forward(headers::set);
    }

    static void forward(Request.Builder request) {
        forward(request::header);
    }

    private static void forward(BiConsumer<String, String> header) {
        AiLevelRequest hints = current();
        if (hints != null && hints.level != null) {
            header.accept(LEVEL, hints.level);
        }
        if (hints != null && hints.turn != null) {
            header.accept(TURN, hints.turn);
        }
    }

    public static Runnable capture(Runnable task) {
        AiLevelRequest captured = current();
        return () -> {
            AiLevelRequest previous = STREAM_HINTS.get();
            install(captured);
            try {
                task.run();
            } finally {
                install(previous);
            }
        };
    }

    private static void install(AiLevelRequest hints) {
        if (hints == null) {
            STREAM_HINTS.remove();
        } else {
            STREAM_HINTS.set(hints);
        }
    }
}
