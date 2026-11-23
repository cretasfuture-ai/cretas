package com.cretas.aims.i18n;

import com.cretas.aims.entity.FactorySettings;
import com.cretas.aims.entity.Notification;
import com.cretas.aims.entity.Reminder;
import com.cretas.aims.entity.foodsafety.ColdChainAlert;
import com.cretas.aims.entity.foodsafety.ColdChainEquipment;
import com.cretas.aims.entity.foodsafety.ColdChainTempReading;
import com.cretas.aims.entity.inventory.SalesOrder;
import com.cretas.aims.repository.FactorySettingsRepository;
import com.cretas.aims.repository.NotificationRepository;
import com.cretas.aims.repository.ReminderRepository;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.repository.foodsafety.ColdChainAlertRepository;
import com.cretas.aims.repository.foodsafety.ColdChainEquipmentRepository;
import com.cretas.aims.repository.foodsafety.ColdChainTempReadingRepository;
import com.cretas.aims.repository.inventory.SalesOrderRepository;
import com.cretas.aims.scheduler.ColdChainMonitoringScheduler;
import com.cretas.aims.scheduler.ReminderScanService;
import com.cretas.aims.service.notification.impl.DbNotificationServiceImpl;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.h2.jdbcx.JdbcDataSource;
import org.springframework.aop.framework.ProxyFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.annotation.AnnotationTransactionAttributeSource;
import org.springframework.transaction.interceptor.TransactionInterceptor;
import org.springframework.transaction.support.TransactionTemplate;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.HashMap;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class NotificationPersistenceContractTest {
    private static final String FACTORY = "F-PERSIST";

    private final UserRepository users = mock(UserRepository.class);
    private final FactorySettingsRepository settings = mock(FactorySettingsRepository.class);
    private final NotificationRepository notifications = mock(NotificationRepository.class);
    private DataSourceTransactionManager manager;
    private JdbcTemplate sql;
    private DbNotificationServiceImpl db;

    @BeforeEach
    void setUp() {
        JdbcDataSource dataSource = new JdbcDataSource();
        dataSource.setURL("jdbc:h2:mem:notify-" + UUID.randomUUID() + ";DB_CLOSE_DELAY=-1");
        manager = new DataSourceTransactionManager(dataSource);
        sql = new JdbcTemplate(dataSource);
        db = transactionalProxy(new DbNotificationServiceImpl(notifications, users,
                new RecipientLocale(users, settings, manager)), DbNotificationServiceImpl.class);
        when(notifications.save(any(Notification.class))).thenAnswer(call -> {
            Notification row = call.getArgument(0);
            sql.update("insert into notifications (recipient, title, body) values (?, ?, ?)",
                    row.getUserId(), row.getTitle(), row.getContent());
            return row;
        });
    }

    @AfterEach
    void shutDownDatabase() {
        sql.execute("SHUTDOWN");
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void realReminderScanCommitsBusinessAndNotificationDespiteLanguageSqlFailure(boolean factoryAlsoFails) {
        createNotifications(255);
        sql.execute("create table reminders (source_order varchar(80))");
        ReminderRepository reminders = mock(ReminderRepository.class);
        when(reminders.save(any(Reminder.class))).thenAnswer(call -> {
            Reminder reminder = call.getArgument(0);
            sql.update("insert into reminders values (?)", reminder.getSourceId());
            return reminder;
        });
        SalesOrderRepository sales = mock(SalesOrderRepository.class);
        SalesOrder order = new SalesOrder();
        order.setId("SO-17");
        order.setFactoryId(FACTORY);
        order.setOrderNumber("SO-17");
        order.setSalespersonId(37L);
        LocalDate today = LocalDate.now();
        order.setRequiredDeliveryDate(today);
        when(sales.findUnpaidForReminderScan(eq(FACTORY), any(), any())).thenReturn(List.of(order));
        when(users.findByIdAndFactoryId(37L, FACTORY)).thenAnswer(call -> failedRepositoryQuery());
        if (factoryAlsoFails) {
            when(settings.findByFactoryId(FACTORY)).thenAnswer(call -> failedRepositoryQuery());
        } else {
            factoryLanguage("it-IT");
        }
        var scanner = transactionalProxy(new ReminderScanService(sales, reminders, db), ReminderScanService.class);

        assertThat(scanner.scanFactory(FACTORY, today)).isEqualTo(1);

        assertThat(sql.queryForList("select source_order from reminders", String.class)).containsExactly("SO-17");
        assertThat(sql.queryForList("select recipient from notifications", Long.class)).containsExactly(37L);
        assertThat(sql.queryForList("select title from notifications", String.class)).containsExactly(factoryAlsoFails
                ? "[收款提醒] 销售订单 SO-17" : "[Promemoria incasso] Ordine di vendita SO-17");
    }

    @ParameterizedTest
    @ValueSource(ints = {200, 255})
    void coldChainPersistsBoundedTitleAndCompleteBodyAndContinuesScanning(int columnWidth) {
        createNotifications(columnWidth);
        factoryLanguage("it-IT");
        var equipment = mock(ColdChainEquipmentRepository.class);
        var readings = mock(ColdChainTempReadingRepository.class);
        var alerts = mock(ColdChainAlertRepository.class);
        String longName = "冷".repeat(185);
        var first = equipment(1L, "FREEZER-000000000001", longName);
        var next = equipment(2L, "FREEZER-000000000002", "Freezer B");
        var following = equipment(3L, "FREEZER-000000000003", "Freezer C");
        var openAlerts = new HashMap<Long, ColdChainAlert>();
        when(equipment.findByActiveTrue()).thenReturn(List.of(first, next), List.of(first, next, following));
        for (var item : List.of(first, next, following)) {
            LocalDateTime now = LocalDateTime.now();
            when(readings.findByEquipmentIdAndRecordedAtAfterOrderByRecordedAtAsc(eq(item.getId()), any()))
                    .thenReturn(List.of(reading(now.minusMinutes(32)), reading(now)));
            when(alerts.findByEquipmentIdAndStatusInOrderByAlertTimeDesc(eq(item.getId()), any()))
                    .thenAnswer(call -> Optional.ofNullable(openAlerts.get(item.getId())).stream().toList());
        }
        when(alerts.save(any(ColdChainAlert.class))).thenAnswer(call -> {
            ColdChainAlert alert = call.getArgument(0);
            alert.setId(alert.getEquipmentId());
            openAlerts.put(alert.getEquipmentId(), alert);
            return alert;
        });
        var scanner = new ColdChainMonitoringScheduler(equipment, readings, alerts, db);
        ReflectionTestUtils.setField(scanner, "enabled", true);

        scanner.deviationCheck();

        List<String> titles = sql.queryForList("select title from notifications order by id", String.class);
        assertThat(titles).hasSize(2);
        assertThat(titles.get(0)).contains(first.getEquipmentCode()).endsWith("…");
        assertThat(titles.get(0).codePointCount(0, titles.get(0).length())).isEqualTo(200);
        assertThat(titles.get(1)).contains(next.getEquipmentCode(), next.getEquipmentName());
        assertThat(sql.queryForList("select body from notifications order by id", String.class).get(0))
                .contains(first.getEquipmentCode(), longName);

        scanner.deviationCheck();

        assertThat(sql.queryForList("select title from notifications order by id", String.class))
                .hasSize(3).startsWith(titles.toArray(String[]::new)).last().asString()
                .contains(following.getEquipmentCode());
    }

    @Test
    void titleAtHistoricalLimitStaysIntactAndOneMoreCharacterMovesTheFullTitleToBody() {
        createNotifications(200);
        String title = "BZ-17 " + "x".repeat(194);
        db.notifyUser(FACTORY, 37L, title, "正文");
        db.notifyUser(FACTORY, 37L, title + "y", "正文");

        assertThat(sql.queryForList("select title from notifications order by id", String.class))
                .containsExactly(title, title.substring(0, 199) + "…");
        assertThat(sql.queryForList("select body from notifications order by id", String.class))
                .containsExactly("正文", "正文\n\n" + title + "y");
    }

    private Object failedRepositoryQuery() {
        // Emulate a REQUIRED repository transaction that marks its enclosing transaction rollback-only.
        return new TransactionTemplate(manager).execute(status ->
                sql.queryForObject("select language from unavailable_preferences", String.class));
    }

    private void createNotifications(int width) {
        sql.execute("create table notifications (id bigint generated always as identity, recipient bigint, "
                + "title varchar(" + width + "), body text)");
    }

    private void factoryLanguage(String language) {
        FactorySettings row = new FactorySettings();
        row.setLanguage(language);
        when(settings.findByFactoryId(FACTORY)).thenReturn(Optional.of(row));
    }

    private <T> T transactionalProxy(T service, Class<T> type) {
        ProxyFactory factory = new ProxyFactory(service);
        factory.setProxyTargetClass(true);
        factory.addAdvice(new TransactionInterceptor(manager, new AnnotationTransactionAttributeSource()));
        return type.cast(factory.getProxy());
    }

    private static ColdChainEquipment equipment(long id, String code, String name) {
        var equipment = new ColdChainEquipment();
        equipment.setId(id);
        equipment.setFactoryId(FACTORY);
        equipment.setEquipmentCode(code);
        equipment.setEquipmentName(name);
        equipment.setType("FREEZER");
        equipment.setUnit("C");
        equipment.setTargetTempMin(new BigDecimal("-20"));
        equipment.setTargetTempMax(new BigDecimal("-18"));
        equipment.setToleranceMinutes(30);
        return equipment;
    }

    private static ColdChainTempReading reading(LocalDateTime time) {
        var reading = new ColdChainTempReading();
        reading.setTemperature(new BigDecimal("-5"));
        reading.setRecordedAt(time);
        return reading;
    }
}
