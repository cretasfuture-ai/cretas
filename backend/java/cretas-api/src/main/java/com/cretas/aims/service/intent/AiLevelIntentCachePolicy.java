package com.cretas.aims.service.intent;

import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.stereotype.Service;

import javax.sql.DataSource;
import java.sql.SQLException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/** The Java LRU predates level selection. An enrolled tenant always reaches the authoritative resolver. */
@Service
@Slf4j
public class AiLevelIntentCachePolicy {
    private final ObjectProvider<DataSource> smartbi;

    public AiLevelIntentCachePolicy(@Qualifier("smartbiPostgresDataSource") ObjectProvider<DataSource> smartbi) {
        this.smartbi = smartbi;
    }

    public boolean bypassLegacyCache(String factoryId) {
        DataSource dataSource = smartbi.getIfAvailable();
        if (dataSource == null) {
            return false;
        }
        // Include pool acquisition in the lookup deadline. No waiting for the
        // business datasource's fallback connection timeout on this path.
        var lookup = new FutureTask<>(() -> hasEnrollment(dataSource, factoryId));
        Thread.startVirtualThread(lookup);
        try {
            return lookup.get(1, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } catch (TimeoutException | ExecutionException e) {
            log.warn("AI level cache lookup unavailable for factory {} ({})", factoryId, e.getClass().getSimpleName());
        } finally {
            lookup.cancel(true);
        }
        return true;
    }

    private boolean hasEnrollment(DataSource dataSource, String factoryId) {
        try (var connection = dataSource.getConnection()) {
            connection.setAutoCommit(false);
            try (var tenant = connection.prepareStatement("SELECT set_config('app.factory_id', ?, true)");
                 var query = connection.prepareStatement(
                         "SELECT 1 FROM smart_bi_ai_level_factory WHERE factory_id = ?")) {
                tenant.setQueryTimeout(1);
                tenant.setString(1, factoryId);
                tenant.execute();
                query.setQueryTimeout(1);
                query.setString(1, factoryId);
                try (var rows = query.executeQuery()) {
                    return rows.next();
                }
            } finally {
                connection.rollback();
            }
        } catch (SQLException e) {
            // A rolling deployment can start Java before the Python-owned migration.
            if ("42P01".equals(e.getSQLState())) {
                return false;
            }
            log.warn("AI level cache lookup failed for factory {} (SQLSTATE {})", factoryId, e.getSQLState());
            return true;
        }
    }
}
