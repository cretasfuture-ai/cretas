package com.cretas.aims.service.intent;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.ObjectProvider;

import javax.sql.DataSource;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Duration;
import java.util.concurrent.CountDownLatch;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.startsWith;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class AiLevelIntentCachePolicyContractTest {
    @SuppressWarnings("unchecked")
    private final ObjectProvider<DataSource> datasource = mock(ObjectProvider.class);
    private final AiLevelIntentCachePolicy policy = new AiLevelIntentCachePolicy(datasource);

    @Test
    void optionalDatasourceAndMigrationBeforeStateKeepLegacyCache() throws SQLException {
        assertFalse(policy.bypassLegacyCache("F1"));
        var source = mock(DataSource.class);
        var connection = mock(Connection.class);
        when(datasource.getIfAvailable()).thenReturn(source);
        when(source.getConnection()).thenReturn(connection);
        when(connection.prepareStatement(startsWith("SELECT set_config"))).thenReturn(mock(PreparedStatement.class));
        when(connection.prepareStatement(startsWith("SELECT 1")))
                .thenThrow(new SQLException("missing migration", "42P01"));
        assertFalse(policy.bypassLegacyCache("F1"));
    }

    @Test
    void onlyEnrolledFactoryBypassesHealthyLookupAndTransactionScopeResets() throws SQLException {
        var source = mock(DataSource.class);
        var connection = mock(Connection.class);
        var setTenant = mock(PreparedStatement.class);
        var query = mock(PreparedStatement.class);
        var rows = mock(ResultSet.class);
        when(datasource.getIfAvailable()).thenReturn(source);
        when(source.getConnection()).thenReturn(connection);
        when(connection.prepareStatement(startsWith("SELECT set_config"))).thenReturn(setTenant);
        when(connection.prepareStatement(startsWith("SELECT 1"))).thenReturn(query);
        when(query.executeQuery()).thenReturn(rows);
        when(rows.next()).thenReturn(false, true);
        assertFalse(policy.bypassLegacyCache("F1"));
        assertTrue(policy.bypassLegacyCache("F2"));
        verify(setTenant).setString(1, "F2");
        verify(query).setString(1, "F2");
    }

    @Test
    void exhaustedPoolKeepsDeadlineAndAvoidsUnverifiedCache() throws SQLException {
        var source = mock(DataSource.class);
        when(datasource.getIfAvailable()).thenReturn(source);
        when(source.getConnection()).thenAnswer(ignored -> {
            new CountDownLatch(1).await();
            throw new AssertionError("latch unexpectedly released");
        });
        assertTimeoutPreemptively(Duration.ofSeconds(3), () -> assertTrue(policy.bypassLegacyCache("F1")));
    }
}
