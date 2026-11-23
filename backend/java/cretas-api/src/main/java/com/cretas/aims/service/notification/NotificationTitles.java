package com.cretas.aims.service.notification;

import com.cretas.aims.entity.Notification;

/** Fits newly generated notifications into both historical notifications.title schemas. */
public final class NotificationTitles {
    // Flyway bootstrap uses 255; original installations and the entity schema use 200.
    private static final int TITLE_LIMIT = 200;

    private NotificationTitles() {
    }

    public static Notification fitForInsert(Notification notification) {
        String title = notification.getTitle();
        if (title == null || title.codePointCount(0, title.length()) <= TITLE_LIMIT) {
            return notification;
        }
        // Catalogs put business identifiers such as the cold-chain equipment code before the free-text name.
        notification.setTitle(title.substring(0, title.offsetByCodePoints(0, TITLE_LIMIT - 1)) + "…");
        String body = notification.getContent();
        notification.setContent(body == null || body.isEmpty() ? title : body + "\n\n" + title);
        return notification;
    }
}
