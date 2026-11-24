package com.cretas.aims.controller;

import com.aliyun.oss.OSS;
import com.cretas.aims.config.OssConfig;
import com.cretas.aims.entity.Attachment;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.exception.GlobalExceptionHandler;
import com.cretas.aims.i18n.RequestLocaleContext;
import com.cretas.aims.dto.customer.CustomerDTO;
import com.cretas.aims.repository.AttachmentRepository;
import com.cretas.aims.repository.CustomerTrackingRecordRepository;
import com.cretas.aims.repository.ProductionReportRepository;
import com.cretas.aims.repository.RoleDefinitionRepository;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.repository.inventory.PurchaseOrderRepository;
import com.cretas.aims.repository.inventory.SalesOrderSuppliedMaterialRequirementRepository;
import com.cretas.aims.security.AttachmentPermissionResolver;
import com.cretas.aims.security.AttachmentRecordReadAccess;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.AuthenticatedActorType;
import com.cretas.aims.security.DataScopeResolver;
import com.cretas.aims.service.CustomerService;
import com.cretas.aims.service.finance.InvoiceService;
import com.cretas.aims.service.finance.PaymentRecordService;
import com.cretas.aims.service.inventory.SalesService;
import com.cretas.aims.service.inventory.PurchaseService;
import com.cretas.aims.service.attachment.AttachmentObjectScope;
import com.cretas.aims.service.attachment.dto.RegisterAttachmentRequest;
import com.cretas.aims.service.attachment.impl.AttachmentServiceImpl;
import com.cretas.aims.service.impl.OssServiceImpl;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.net.URI;
import java.util.Date;
import java.util.List;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

class OssBusinessAttachmentReadContractTest {
    private static final String FACTORY = "TEST-A";
    private static final String ROUTE = "/api/mobile/{factoryId}/attachments/A1/download-url";
    private static final String KEY = FACTORY + "/attachments/2026/11/24/file.pdf";
    private static final String MEDIA = "https://cretas-media-a.oss-cn-shanghai.aliyuncs.com";

    private final AttachmentRepository attachments = mock(AttachmentRepository.class);
    private final OSS sdk = mock(OSS.class);
    private final AttachmentPermissionResolver permissions = mock(AttachmentPermissionResolver.class);
    private final AttachmentRecordReadAccess recordAccess = mock(AttachmentRecordReadAccess.class);
    private final Attachment record = new Attachment();
    private MockMvc mvc;
    private AttachmentServiceImpl service;

    @BeforeEach
    void setup() {
        var config = new OssConfig();
        config.setMediaBucket("cretas-media-a");
        config.setAudioBucket("cretas-audio-a");
        var oss = new OssServiceImpl(sdk, config);
        service = new AttachmentServiceImpl(attachments, mock(ProductionReportRepository.class),
                mock(PurchaseOrderRepository.class), oss, config);
        record.setId("A1");
        record.setFactoryId(FACTORY);
        record.setEntityType(Attachment.EntityType.SHIPMENT);
        record.setEntityId("S1");
        record.setFileUrl(MEDIA + "/" + KEY);
        when(attachments.findByFactoryIdAndId(FACTORY, "A1")).thenReturn(Optional.of(record));
        var controller = new AttachmentController(service, permissions, attachments);
        org.springframework.test.util.ReflectionTestUtils.setField(controller, "attachmentRecordAccess", recordAccess);
        mvc = MockMvcBuilders.standaloneSetup(controller)
                .setControllerAdvice(new GlobalExceptionHandler()).build();
    }

    @Test
    void authorisedReadsMintFreshLinksAndKeepTheStoredValue() throws Exception {
        String original = record.getFileUrl();
        String first = MEDIA + "/" + KEY + "?sig=first";
        String second = MEDIA + "/" + KEY + "?sig=second";
        when(sdk.generatePresignedUrl(eq("cretas-media-a"), eq(KEY), any(Date.class)))
                .thenReturn(URI.create(first).toURL(), URI.create(second).toURL());

        mvc.perform(get(ROUTE, FACTORY))
                .andExpect(status().isOk()).andExpect(header().string("Cache-Control", "no-store"))
                .andExpect(jsonPath("$.data.url").value(first));
        assertThat(record.getFileUrl()).isEqualTo(original);
        mvc.perform(get(ROUTE, FACTORY))
                .andExpect(status().isOk()).andExpect(jsonPath("$.data.url").value(second));

        assertThat(record.getFileUrl()).isEqualTo(original);
        verify(recordAccess, times(2)).require(FACTORY, record);
        verify(sdk, times(2)).generatePresignedUrl(eq("cretas-media-a"), eq(KEY), argThat(expiration ->
                expiration.getTime() > System.currentTimeMillis()
                        && expiration.getTime() <= System.currentTimeMillis() + 300_000L));
        verify(attachments, never()).save(any());
    }

    @Test
    void differentFactoryCannotReadRecord() throws Exception {
        mvc.perform(get(ROUTE, "TEST-B")).andExpect(status().isNotFound());
        verifyNoInteractions(sdk);
    }

    @Test
    void recordPermissionIsRequiredBeforeSigning() throws Exception {
        doThrow(new BusinessException(403, "Denied")).when(permissions)
                .requireRead(any(), eq(Attachment.EntityType.SHIPMENT));
        mvc.perform(get(ROUTE, FACTORY)).andExpect(status().isForbidden());
        verifyNoInteractions(sdk);
    }

    @Test
    void parentRecordPermissionIsRequiredEvenWithModuleAccess() throws Exception {
        doThrow(new BusinessException(403, "Parent record access denied")).when(recordAccess).require(FACTORY, record);
        mvc.perform(get(ROUTE, FACTORY)).andExpect(status().isForbidden());
        verifyNoInteractions(sdk);
    }

    @Test
    void directShipmentWithoutOrderUsesTheCustomerRecordPermission() throws Exception {
        var sales = mock(SalesService.class);
        var customers = mock(CustomerService.class);
        var shipment = new com.cretas.aims.entity.inventory.SalesDeliveryRecord();
        shipment.setCustomerId("C1");
        when(sales.getDeliveryRecordById(FACTORY, "S1")).thenReturn(shipment);
        var users = mock(UserRepository.class);
        var user = mock(com.cretas.aims.entity.User.class);
        when(user.getRoleCode()).thenReturn("operator");
        when(user.getFactoryId()).thenReturn(FACTORY);
        when(users.findById(42L)).thenReturn(Optional.of(user));
        var rowScope = new DataScopeResolver(users, mock(RoleDefinitionRepository.class));
        var actor = new AuthenticatedActor(AuthenticatedActorType.FACTORY_USER, 42L, FACTORY, "operator");
        var requirements = mock(SalesOrderSuppliedMaterialRequirementRepository.class);
        var resolver = new AttachmentRecordReadAccess(customers, sales, mock(InvoiceService.class),
                mock(PaymentRecordService.class), mock(CustomerTrackingRecordRepository.class), rowScope,
                mock(PurchaseService.class), requirements);
        var controller = new AttachmentController(service, permissions, attachments);
        org.springframework.test.util.ReflectionTestUtils.setField(controller, "attachmentRecordAccess", resolver);
        var route = MockMvcBuilders.standaloneSetup(controller).setControllerAdvice(new GlobalExceptionHandler()).build();
        String signed = MEDIA + "/" + KEY + "?sig=direct";
        when(sdk.generatePresignedUrl(eq("cretas-media-a"), eq(KEY), any(Date.class)))
                .thenReturn(URI.create(signed).toURL());

        when(customers.getCustomerById(FACTORY, "C1")).thenReturn(CustomerDTO.builder().createdBy(42L).build());
        route.perform(get(ROUTE, FACTORY).requestAttr(AuthenticatedActor.REQUEST_ATTRIBUTE, actor))
                .andExpect(status().isOk()).andExpect(jsonPath("$.data.url").value(signed));
        when(customers.getCustomerById(FACTORY, "C1")).thenReturn(CustomerDTO.builder().createdBy(43L).build());
        route.perform(get(ROUTE, FACTORY).requestAttr(AuthenticatedActor.REQUEST_ATTRIBUTE, actor))
                .andExpect(status().isForbidden());
        verify(sales, never()).getSalesOrderById(any(), any());
        verify(sdk, times(1)).generatePresignedUrl(eq("cretas-media-a"), eq(KEY), any(Date.class));

        record.setEntityType(Attachment.EntityType.CUSTOMER_SUPPLIED_RECEIPT);
        var requirement = new com.cretas.aims.entity.inventory.SalesOrderSuppliedMaterialRequirement();
        requirement.setFactoryId(FACTORY);
        requirement.setSalesOrderId("SO1");
        when(requirements.findById("S1")).thenReturn(Optional.of(requirement));
        var order = mock(com.cretas.aims.entity.inventory.SalesOrder.class);
        when(sales.getSalesOrderById(FACTORY, "SO1")).thenReturn(order);
        when(order.getCreatedBy()).thenReturn(42L);
        route.perform(get(ROUTE, FACTORY).requestAttr(AuthenticatedActor.REQUEST_ATTRIBUTE, actor))
                .andExpect(status().isOk()).andExpect(jsonPath("$.data.url").value(signed));
        when(order.getCreatedBy()).thenReturn(43L);
        route.perform(get(ROUTE, FACTORY).requestAttr(AuthenticatedActor.REQUEST_ATTRIBUTE, actor))
                .andExpect(status().isForbidden());
        verify(sdk, times(2)).generatePresignedUrl(eq("cretas-media-a"), eq(KEY), any(Date.class));
    }

    @Test
    void newYieldEvidenceCanOnlyBeBoundByItsUploader() {
        for (String kind : List.of("images", "videos")) {
            String key = FACTORY + "/" + kind + "/yield-evidence/uploader/42/2026/11/24/example.png";
            AttachmentObjectScope.requireYieldEvidenceOwner(FACTORY, 42L, List.of(MEDIA + "/" + key), null);
            AttachmentObjectScope.requireYieldEvidenceOwner(FACTORY, 43L, List.of(key), List.of(key));
            org.assertj.core.api.Assertions.assertThatThrownBy(() ->
                            AttachmentObjectScope.requireYieldEvidenceOwner(FACTORY, 43L, List.of(key), null))
                    .isInstanceOf(BusinessException.class)
                    .extracting(error -> ((BusinessException) error).getErrorCode()).isEqualTo("OSS_BINDING_DENIED");
        }
    }

    @Test
    void historicalObjectHasReadableErrorAndNeverReachesSdk() throws Exception {
        record.setFileUrl(record.getFileUrl().replace("cretas-media-a.", "cretas-media."));
        mvc.perform(get(ROUTE, FACTORY)).andExpect(status().isGone())
                .andExpect(jsonPath("$.message").value("历史附件暂时打不开"))
                .andExpect(jsonPath("$.errorCode").value("OSS_HISTORICAL_UNAVAILABLE"));
        verifyNoInteractions(sdk);
    }

    @org.junit.jupiter.params.ParameterizedTest
    @org.junit.jupiter.params.provider.CsvSource({
            "en-US,This historical attachment is temporarily unavailable.",
            "it-IT,L’allegato storico è temporaneamente non disponibile."
    })
    void historicalObjectUsesRequestLanguage(String locale, String expected) throws Exception {
        record.setFileUrl(record.getFileUrl().replace("cretas-media-a.", "cretas-media."));
        try (var ignored = RequestLocaleContext.bind(locale)) {
            mvc.perform(get(ROUTE, FACTORY)).andExpect(status().isGone())
                    .andExpect(jsonPath("$.message").value(expected));
        }
        verifyNoInteractions(sdk);
    }

    @Test
    void signerFailureDoesNotReturnTheStoredUrl() throws Exception {
        when(sdk.generatePresignedUrl(anyString(), anyString(), any(Date.class)))
                .thenThrow(new IllegalStateException("SDK read signing unavailable"));
        mvc.perform(get(ROUTE, FACTORY)).andExpect(status().isServiceUnavailable())
                .andExpect(jsonPath("$.errorCode").value("OSS_READ_UNAVAILABLE"))
                .andExpect(jsonPath("$.data.url").doesNotExist());
    }

    @Test
    void crossFactoryObjectAndDifferentBusinessDirectoryCannotBeSigned() throws Exception {
        record.setFileUrl(MEDIA + "/TEST-B/attachments/2026/11/24/file.pdf");
        mvc.perform(get(ROUTE, FACTORY)).andExpect(status().isNotFound());
        record.setFileUrl(MEDIA + "/" + FACTORY + "/files/invoices/2026/11/24/file.pdf");
        mvc.perform(get(ROUTE, FACTORY)).andExpect(status().isNotFound());
        verifyNoInteractions(sdk);
    }

    @Test
    void uploadGrantCanOnlyBeRegisteredByItsUploaderOrForItsBoundRecord() {
        var ownUpload = new RegisterAttachmentRequest();
        ownUpload.setFileCategory(Attachment.FileCategory.DOCUMENT);
        ownUpload.setEntityType(Attachment.EntityType.RD_SAMPLE);
        ownUpload.setEntityId("SAMPLE-1");
        ownUpload.setFileUrl(MEDIA + "/" + FACTORY + "/attachments/uploader/42/2026/11/24/file.pdf");
        when(attachments.save(any(Attachment.class))).thenAnswer(invocation -> invocation.getArgument(0));
        assertThat(service.register(FACTORY, ownUpload, 42L).getFileUrl()).isEqualTo(ownUpload.getFileUrl());

        org.assertj.core.api.Assertions.assertThatThrownBy(() -> service.register(FACTORY, ownUpload, 43L))
                .isInstanceOf(BusinessException.class)
                .extracting(error -> ((BusinessException) error).getErrorCode()).isEqualTo("OSS_BINDING_DENIED");
        ownUpload.setFileUrl(MEDIA + "/" + KEY);
        org.assertj.core.api.Assertions.assertThatThrownBy(() -> service.register(FACTORY, ownUpload, 42L))
                .isInstanceOf(BusinessException.class)
                .extracting(error -> ((BusinessException) error).getErrorCode()).isEqualTo("OSS_BINDING_DENIED");
        verify(attachments, times(1)).save(any(Attachment.class));
    }
}
