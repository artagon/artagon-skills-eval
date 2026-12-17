use std::net::SocketAddr;
use std::time::Duration;

use axum::http::{Method, Request, Response, Uri, header};
use hook_policy::{DomainError, LoopbackBindAddr, ReasonCode};
use http_body_util::{BodyExt, Full, Limited};
use hyper::body::Bytes;
use hyper_util::rt::TokioIo;
use opentelemetry::KeyValue;
use opentelemetry::metrics::{Counter, Histogram, MeterProvider};
use opentelemetry::trace::{Span, Tracer, TracerProvider};
use opentelemetry_http::{HttpClient, HttpError};
use opentelemetry_otlp::{WithExportConfig, WithHttpConfig};
use opentelemetry_sdk::{
    Resource,
    metrics::SdkMeterProvider,
    trace::{SdkTracer, SdkTracerProvider},
};

use super::Event;

const TIMEOUT: Duration = Duration::from_secs(2);
const MAX_REPLY: usize = 256 * 1024;

#[derive(Clone, Debug)]
struct DirectHttp {
    runtime: tokio::runtime::Handle,
    address: SocketAddr,
    path: String,
}

#[async_trait::async_trait]
impl HttpClient for DirectHttp {
    async fn send_bytes(&self, request: Request<Bytes>) -> Result<Response<Bytes>, HttpError> {
        let path = self.path.clone();
        let address = self.address;
        let body = request.into_body();
        let task = self.runtime.spawn(async move {
            tokio::time::timeout(TIMEOUT, async move {
                let stream = tokio::net::TcpStream::connect(address).await?;
                let (mut handle, connection) =
                    hyper::client::conn::http1::handshake(TokioIo::new(stream)).await?;
                let connection = tokio::spawn(async move {
                    let _ = connection.await;
                });
                let result = async {
                    // This boundary discards ambient exporter headers and routing.
                    let request = Request::builder()
                        .method(Method::POST)
                        .uri(path)
                        .header(header::HOST, address.to_string())
                        .header(header::CONTENT_TYPE, "application/x-protobuf")
                        .header(header::CONNECTION, "close")
                        .body(Full::new(body))?;
                    let response = handle.send_request(request).await?;
                    let (parts, incoming) = response.into_parts();
                    if !parts.status.is_success() {
                        return Err(HttpError::from("OTLP collector rejected the export"));
                    }
                    let bytes = Limited::new(incoming, MAX_REPLY)
                        .collect()
                        .await?
                        .to_bytes();
                    Ok::<_, HttpError>(Response::from_parts(parts, bytes))
                }
                .await;
                connection.abort();
                result
            })
            .await?
        });
        task.await?
    }
}

pub(super) struct Export {
    tracer: SdkTracer,
    _tracer_provider: SdkTracerProvider,
    _meter_provider: SdkMeterProvider,
    counter: Counter<u64>,
    latency: Histogram<u64>,
}

impl Export {
    pub(super) fn open(base: &str) -> Result<Self, DomainError> {
        let invalid = || {
            DomainError::policy(
                ReasonCode::PolicyViolation,
                "OTLP needs an HTTP loopback URL and explicit port",
            )
        };
        let uri: Uri = base.parse().map_err(|_| invalid())?;
        let authority = uri.authority().ok_or_else(invalid)?;
        let bind = LoopbackBindAddr::parse(authority.as_str()).map_err(|_| invalid())?;
        let address = bind.as_socket_addr();
        if uri.scheme_str() != Some("http")
            || uri.query().is_some()
            || uri.path() != "/"
            || bind.port() == 0
            || authority.as_str() != address.to_string()
            || !matches!(bind.ip().to_string().as_str(), "127.0.0.1" | "::1")
        {
            return Err(invalid());
        }
        let runtime = tokio::runtime::Handle::try_current()
            .map_err(|_| DomainError::internal("OTLP needs a runtime"))?;
        let client = |path: &str| DirectHttp {
            runtime: runtime.clone(),
            address,
            path: path.to_owned(),
        };
        let traces = opentelemetry_otlp::SpanExporter::builder()
            .with_http()
            .with_protocol(opentelemetry_otlp::Protocol::HttpBinary)
            .with_endpoint(format!("http://{address}/v1/traces"))
            .with_timeout(TIMEOUT)
            .with_headers(Default::default())
            .with_http_client(client("/v1/traces"))
            .build()
            .map_err(|_| crate::engine::io_error("Cannot configure OTLP trace exporter"))?;
        let metrics = opentelemetry_otlp::MetricExporter::builder()
            .with_http()
            .with_protocol(opentelemetry_otlp::Protocol::HttpBinary)
            .with_endpoint(format!("http://{address}/v1/metrics"))
            .with_timeout(TIMEOUT)
            .with_headers(Default::default())
            .with_http_client(client("/v1/metrics"))
            .build()
            .map_err(|_| crate::engine::io_error("Cannot configure OTLP metric exporter"))?;
        let resource = Resource::builder_empty()
            .with_service_name("agent-gen-hooks")
            .build();
        let trace = SdkTracerProvider::builder()
            .with_resource(resource.clone())
            .with_batch_exporter(traces)
            .build();
        let tracer = trace.tracer("agent-gen-hooks");
        let reader = opentelemetry_sdk::metrics::PeriodicReader::builder(metrics)
            .with_interval(Duration::from_secs(30))
            .build();
        let meter = SdkMeterProvider::builder()
            .with_resource(resource)
            .with_reader(reader)
            .build();
        let instrumenter = meter.meter("agent-gen-hooks");
        let counter = instrumenter.u64_counter("hook.evaluations").build();
        let latency = instrumenter
            .u64_histogram("hook.duration")
            .with_unit("us")
            .build();
        Ok(Self {
            tracer,
            _tracer_provider: trace,
            _meter_provider: meter,
            counter,
            latency,
        })
    }

    pub(super) fn record(&self, event: &Event<'_>) {
        let attributes = [
            KeyValue::new("harness", event.harness.to_owned()),
            KeyValue::new("wire_event", event.wire_event.to_owned()),
            KeyValue::new("rule_id", event.rule_id.to_owned()),
            KeyValue::new("verdict", event.verdict),
            KeyValue::new("reason_code", event.reason_code.to_owned()),
        ];
        let mut span = self.tracer.start("hook.evaluate");
        for attribute in &attributes {
            span.set_attribute(attribute.clone());
        }
        span.end();
        self.counter.add(1, &attributes);
        self.latency.record(event.duration_us, &attributes);
    }
}
