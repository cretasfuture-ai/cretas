package com.cretas.aims.service.inventory;

import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.ConnectionCallback;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import java.sql.Connection;
import java.sql.SQLException;

/**
 * Coordinates inventory reservation with transactions that acquire batches in
 * their business order (including transactions interleaving raw and WIP rows).
 * Take this before the order, delivery, plan or inventory locks. Reservations
 * still serialize against one another on the exact ordered candidate rows.
 */
@Component
@RequiredArgsConstructor
public class FinishedGoodsReservationLock {
    private static final String GROUP = "fg-reservation:group";
    private static final String FACTORY_PREFIX = "fg-reservation:factory:";

    private final JdbcTemplate jdbc;

    @Value("${cretas.sales.cross-factory.enabled:false}")
    private boolean crossFactoryEnabled;

    @Transactional(propagation = Propagation.MANDATORY)
    public void beforeReservation(String factoryId) {
        // Group-pool reservations can touch any factory. The exclusive group
        // lock also coordinates with physical writes in other JVMs.
        acquire(factoryId, crossFactoryEnabled, true);
    }

    @Transactional(propagation = Propagation.MANDATORY)
    public void beforeMultiBatchWrite(String factoryId) {
        acquire(factoryId, false, false);
    }

    private void acquire(String factoryId, boolean groupExclusive, boolean factoryShared) {
        jdbc.execute((ConnectionCallback<Void>) connection -> {
            if ("H2".equals(connection.getMetaData().getDatabaseProductName())) {
                // Embedded JPA test contexts have no PostgreSQL advisory locks.
                return null;
            }
            lock(connection, GROUP, !groupExclusive);
            if (!groupExclusive) {
                lock(connection, FACTORY_PREFIX + factoryId, factoryShared);
            }
            return null;
        });
    }

    private void lock(Connection connection, String key, boolean shared) throws SQLException {
        String sql = shared
                ? "SELECT pg_advisory_xact_lock_shared(hashtextextended(?, 0))"
                : "SELECT pg_advisory_xact_lock(hashtextextended(?, 0))";
        try (var statement = connection.prepareStatement(sql)) {
            statement.setString(1, key);
            statement.execute();
        }
    }
}
