FROM golang:1.26-alpine AS build
WORKDIR /src
COPY main.go .
RUN CGO_ENABLED=0 go build -o /proxy main.go

FROM alpine:latest
COPY --from=build /proxy /proxy
EXPOSE 3128
ENTRYPOINT ["/proxy"]
