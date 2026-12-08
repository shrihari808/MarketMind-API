import { useState, useCallback, useRef, useEffect } from 'react';
import { MarketDataQuoteItem, SourceCitation } from '../types/api';
import { SSEStatusPayload, SSEErrorPayload, SSECompletePayload } from '../types/sse';
import { buildApiUrl } from '../lib/api';

export interface StreamState {
  isStreaming: boolean;
  statusStep: string;
  statusMessage: string;
  streamedText: string;
  sources: SourceCitation[];
  marketData: MarketDataQuoteItem[];
  error: string | null;
}

export function useSSEStream(clientId: string) {
  const [streamState, setStreamState] = useState<StreamState>({
    isStreaming: false,
    statusStep: '',
    statusMessage: '',
    streamedText: '',
    sources: [],
    marketData: [],
    error: null,
  });

  const abortControllerRef = useRef<AbortController | null>(null);
  const pendingTextRef = useRef<string>('');
  const rafIdRef = useRef<number | null>(null);
  const streamIdRef = useRef<number>(0);

  const cancelScheduledRaf = useCallback(() => {
    if (rafIdRef.current !== null) {
      cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
  }, []);

  const scheduleTokenFlush = useCallback((streamId: number) => {
    if (rafIdRef.current !== null) return;
    rafIdRef.current = requestAnimationFrame(() => {
      rafIdRef.current = null;
      if (streamIdRef.current !== streamId) return;
      const latestText = pendingTextRef.current;
      setStreamState((prev) => ({
        ...prev,
        streamedText: latestText,
        statusMessage: '',
      }));
    });
  }, []);

  useEffect(() => {
    return () => {
      streamIdRef.current += 1;
      cancelScheduledRaf();
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
        abortControllerRef.current = null;
      }
    };
  }, [cancelScheduledRaf]);

  const stopStreaming = useCallback(() => {
    cancelScheduledRaf();
    const flushedText = pendingTextRef.current;
    setStreamState((prev) => ({
      ...prev,
      isStreaming: false,
      streamedText: flushedText || prev.streamedText,
      statusMessage: prev.isStreaming ? 'Request paused by user.' : prev.statusMessage,
    }));
    streamIdRef.current += 1;
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
  }, [cancelScheduledRaf]);

  const startStream = useCallback(
    async ({
      endpoint,
      body,
      isFormData = false,
      onToken,
      onComplete,
      onError,
    }: {
      endpoint: string;
      body: any;
      isFormData?: boolean;
      onToken?: (token: string, fullText: string) => void;
      onComplete?: (
        fullText: string,
        sources: SourceCitation[],
        marketData: MarketDataQuoteItem[],
        completePayload?: SSECompletePayload
      ) => void;
      onError?: (errorPayload: SSEErrorPayload) => boolean | void;
    }) => {
      // Advance stream generation before aborting any prior stream so stale
      // catch/finally blocks from superseded streams cannot clobber state.
      const streamId = ++streamIdRef.current;
      cancelScheduledRaf();
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
      }
      pendingTextRef.current = '';

      const controller = new AbortController();
      abortControllerRef.current = controller;

      setStreamState({
        isStreaming: true,
        statusStep: 'init',
        statusMessage: 'Connecting to MarketMind AI engine...',
        streamedText: '',
        sources: [],
        marketData: [],
        error: null,
      });

      let accumulatedText = '';
      let accumulatedSources: SourceCitation[] = [];
      let accumulatedMarketData: MarketDataQuoteItem[] = [];
      let completePayload: SSECompletePayload | undefined = undefined;

      try {
        const headers: Record<string, string> = {
          'Accept': 'text/event-stream',
          'X-Client-ID': clientId,
        };

        let requestBody: any = body;
        if (!isFormData) {
          headers['Content-Type'] = 'application/json';
          requestBody = JSON.stringify(body);
        }

        const response = await fetch(buildApiUrl(endpoint), {
          method: 'POST',
          headers,
          body: requestBody,
          signal: controller.signal,
        });

        if (streamIdRef.current !== streamId) return;

        if (response.status === 429) {
          const retry = response.headers.get('Retry-After') || '60';
          const rateMsg = `Rate limit exceeded (25 req/min). Please try again in ${retry} seconds.`;
          const handled = onError?.({ code: 'RATE_LIMITED', message: rateMsg });
          if (handled === true) {
            if (streamIdRef.current === streamId) {
              setStreamState((prev) => ({
                ...prev,
                isStreaming: false,
                statusMessage: '',
              }));
            }
            return;
          }
          throw new Error(rateMsg);
        }

        if (!response.ok) {
          let errText = `Server error ${response.status}: ${response.statusText}`;
          let errorPayload: SSEErrorPayload = { message: errText };
          try {
            const errJson = await response.json();
            errText = errJson.message || errJson.detail || errJson.error || errText;
            errorPayload = {
              code: errJson.code,
              message: errText,
              error: errJson.error,
              detail: errJson.detail,
            };
          } catch {
            // ignore
          }
          const handled = onError?.(errorPayload);
          if (handled === true) {
            if (streamIdRef.current === streamId) {
              setStreamState((prev) => ({
                ...prev,
                isStreaming: false,
                statusMessage: '',
              }));
            }
            return;
          }
          throw new Error(errText);
        }

        if (!response.body) {
          throw new Error('Response body is empty');
        }

        const reader = response.body.getReader();
        const decoder = new TextDecoder('utf-8');
        let buffer = '';
        let currentEvent = 'message';

        while (true) {
          const { done, value } = await reader.read();
          if (streamIdRef.current !== streamId) {
            try {
              await reader.cancel();
            } catch {
              // ignore
            }
            return;
          }
          if (done) break;

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() || ''; // Keep trailing incomplete line in buffer

          for (const line of lines) {
            if (streamIdRef.current !== streamId) return;
            const trimmed = line.trim();
            if (!trimmed) {
              currentEvent = 'message';
              continue;
            }

            if (trimmed.startsWith('event:')) {
              currentEvent = trimmed.replace('event:', '').trim();
            } else if (trimmed.startsWith('data:')) {
              const rawData = trimmed.replace('data:', '').trim();
              if (!rawData) continue;

              let parsed: any = null;
              let isJson = false;
              try {
                parsed = JSON.parse(rawData);
                isJson = true;
              } catch {
                isJson = false;
              }

              if (streamIdRef.current !== streamId) return;

              if (!isJson) {
                // If it's a JSON parse error on non-json plain text stream, treat as raw token
                if (currentEvent === 'token' || currentEvent === 'message') {
                  accumulatedText += rawData;
                  pendingTextRef.current = accumulatedText;
                  scheduleTokenFlush(streamId);
                  if (onToken) onToken(rawData, accumulatedText);
                }
                continue;
              }

              // 1. Token chunk detection (by event or payload fields)
              if (currentEvent === 'token' || parsed.token !== undefined || parsed.text !== undefined) {
                const tokenStr = parsed.token ?? parsed.text ?? (typeof parsed === 'string' ? parsed : '');
                accumulatedText += tokenStr;
                pendingTextRef.current = accumulatedText;
                scheduleTokenFlush(streamId);
                if (onToken) onToken(tokenStr, accumulatedText);
              }
              // 2. Sources metadata detection
              else if (currentEvent === 'sources' || parsed.sources !== undefined) {
                const sourcesList = parsed.sources || (Array.isArray(parsed) ? parsed : []);
                if (Array.isArray(sourcesList)) {
                  accumulatedSources = sourcesList;
                  setStreamState((prev) => ({
                    ...prev,
                    sources: accumulatedSources,
                  }));
                }
              }
              // 3. Market data snapshot detection
              else if (currentEvent === 'market_data' || Array.isArray(parsed.quotes)) {
                const quotesList = Array.isArray(parsed.quotes)
                  ? parsed.quotes
                  : Array.isArray(parsed)
                    ? parsed
                    : [];
                if (quotesList.length > 0) {
                  accumulatedMarketData = quotesList as MarketDataQuoteItem[];
                  setStreamState((prev) => ({
                    ...prev,
                    marketData: accumulatedMarketData,
                  }));
                }
              }
              // 4. Status stepper detection
              else if (currentEvent === 'status' || parsed.step !== undefined) {
                const statusPayload = parsed as SSEStatusPayload;
                setStreamState((prev) => ({
                  ...prev,
                  statusStep: statusPayload.step || 'processing',
                  statusMessage: statusPayload.message || 'Processing query...',
                }));
              }
              // 5. Complete event detection
              else if (currentEvent === 'complete' || parsed.tokens_used !== undefined) {
                completePayload = parsed as SSECompletePayload;
              }
              // 6. Error event detection
              else if (currentEvent === 'error' || parsed.error !== undefined) {
                const errorPayload = parsed as SSEErrorPayload;
                const handled = onError?.(errorPayload);
                if (handled === true) {
                  try {
                    await reader.cancel();
                  } catch {
                    // ignore
                  }
                  if (streamIdRef.current === streamId) {
                    setStreamState((prev) => ({
                      ...prev,
                      isStreaming: false,
                      statusMessage: '',
                    }));
                  }
                  return;
                }
                throw new Error(errorPayload.message || errorPayload.error || errorPayload.detail || 'Streaming error');
              }
            }
          }
        }

        if (streamIdRef.current !== streamId) return;
        cancelScheduledRaf();
        pendingTextRef.current = accumulatedText;
        setStreamState((prev) => ({
          ...prev,
          isStreaming: false,
          streamedText: accumulatedText,
          statusStep: 'complete',
          statusMessage: '',
        }));

        if (onComplete) {
          onComplete(accumulatedText, accumulatedSources, accumulatedMarketData, completePayload);
        }
      } catch (err: any) {
        if (streamIdRef.current !== streamId) return;
        cancelScheduledRaf();
        const flushedText = pendingTextRef.current;
        if (err.name === 'AbortError') {
          setStreamState((prev) => ({
            ...prev,
            isStreaming: false,
            streamedText: flushedText || prev.streamedText,
            statusMessage: 'Request paused by user.',
          }));
        } else {
          const message = err.message || 'An unexpected error occurred during streaming.';
          setStreamState((prev) => ({
            ...prev,
            isStreaming: false,
            streamedText: flushedText || prev.streamedText,
            error: message,
          }));
        }
      } finally {
        if (streamIdRef.current === streamId && abortControllerRef.current === controller) {
          abortControllerRef.current = null;
        }
      }
    },
    [clientId, cancelScheduledRaf, scheduleTokenFlush]
  );

  return {
    ...streamState,
    startStream,
    stopStreaming,
  };
}
