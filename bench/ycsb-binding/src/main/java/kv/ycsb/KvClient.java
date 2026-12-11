package kv.ycsb;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.Set;
import java.util.Vector;
import site.ycsb.ByteIterator;
import site.ycsb.DB;
import site.ycsb.DBException;
import site.ycsb.Status;
import site.ycsb.StringByteIterator;

/**
 * YCSB binding for the kv coordinator REST API.
 *
 * Insert and update both issue PUT, which replaces the whole item: update is a full replace, not a partial merge.
 * Scan is not supported, so workload E cannot run.
 */
public class KvClient extends DB {
  static final String URL_PROPERTY = "kv.url";
  /** Bearer JWT (ADR-0018): the coordinator rejects every /tables request without one. */
  static final String TOKEN_PROPERTY = "kv.token";
  static final String TABLE = "usertable";
  static final String KEY_ATTRIBUTE = "ycsb_key";

  private static final Duration CONNECT_TIMEOUT = Duration.ofSeconds(5);
  private static final Duration REQUEST_TIMEOUT = Duration.ofSeconds(10);

  private static final int HTTP_OK = 200;
  private static final int HTTP_CREATED = 201;
  private static final int HTTP_NOT_FOUND = 404;
  private static final int HTTP_MULTIPLE_CHOICES = 300;

  private static final ObjectMapper JSON = new ObjectMapper();
  private static final TypeReference<Map<String, String>> STRING_MAP = new TypeReference<>() {};

  private HttpClient http;
  private String baseUrl;
  private String authorization;

  @Override
  public void init() throws DBException {
    baseUrl = getProperties().getProperty(URL_PROPERTY);
    if (baseUrl == null || baseUrl.isBlank()) {
      throw new DBException("missing required property " + URL_PROPERTY);
    }
    baseUrl = baseUrl.replaceAll("/+$", "");
    String token = getProperties().getProperty(TOKEN_PROPERTY);
    if (token == null || token.isBlank()) {
      throw new DBException("missing required property " + TOKEN_PROPERTY);
    }
    authorization = "Bearer " + token.strip();
    // HTTP/1.1 only: the default h2c upgrade attempt drops the request body on the Python server.
    http = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1)
        .connectTimeout(CONNECT_TIMEOUT).build();
    try {
      String body = JSON.writeValueAsString(Map.of("name", TABLE, "partition_key", KEY_ATTRIBUTE));
      HttpResponse<String> response = http.send(
          request("/tables").header("Content-Type", "application/json")
              .POST(HttpRequest.BodyPublishers.ofString(body)).build(),
          HttpResponse.BodyHandlers.ofString());
      if (response.statusCode() != HTTP_OK && response.statusCode() != HTTP_CREATED) {
        throw new DBException("create table failed: " + response.statusCode() + " " + response.body());
      }
    } catch (DBException e) {
      throw e;
    } catch (InterruptedException e) {
      Thread.currentThread().interrupt();
      throw new DBException(e);
    } catch (Exception e) {
      throw new DBException(e);
    }
  }

  @Override
  public Status read(String table, String key, Set<String> fields, Map<String, ByteIterator> result) {
    try {
      HttpResponse<String> response = http.send(
          request(itemPath(key)).GET().build(), HttpResponse.BodyHandlers.ofString());
      Status status = toStatus(response.statusCode());
      if (status != Status.OK) {
        return status;
      }
      Map<String, String> item = JSON.readValue(response.body(), STRING_MAP);
      for (Map.Entry<String, String> field : item.entrySet()) {
        boolean wanted = fields == null ? !KEY_ATTRIBUTE.equals(field.getKey()) : fields.contains(field.getKey());
        if (wanted) {
          result.put(field.getKey(), new StringByteIterator(field.getValue()));
        }
      }
      return Status.OK;
    } catch (InterruptedException e) {
      Thread.currentThread().interrupt();
      return Status.ERROR;
    } catch (Exception e) {
      return Status.ERROR;
    }
  }

  @Override
  public Status scan(String table, String startkey, int recordcount, Set<String> fields,
      Vector<java.util.HashMap<String, ByteIterator>> result) {
    return Status.NOT_IMPLEMENTED;
  }

  @Override
  public Status update(String table, String key, Map<String, ByteIterator> values) {
    return put(key, values);
  }

  @Override
  public Status insert(String table, String key, Map<String, ByteIterator> values) {
    return put(key, values);
  }

  @Override
  public Status delete(String table, String key) {
    try {
      HttpResponse<Void> response = http.send(
          request(itemPath(key)).DELETE().build(), HttpResponse.BodyHandlers.discarding());
      return toStatus(response.statusCode());
    } catch (InterruptedException e) {
      Thread.currentThread().interrupt();
      return Status.ERROR;
    } catch (Exception e) {
      return Status.ERROR;
    }
  }

  private Status put(String key, Map<String, ByteIterator> values) {
    try {
      String body = JSON.writeValueAsString(StringByteIterator.getStringMap(values));
      HttpResponse<Void> response = http.send(
          request(itemPath(key)).header("Content-Type", "application/json")
              .PUT(HttpRequest.BodyPublishers.ofString(body)).build(),
          HttpResponse.BodyHandlers.discarding());
      return toStatus(response.statusCode());
    } catch (InterruptedException e) {
      Thread.currentThread().interrupt();
      return Status.ERROR;
    } catch (Exception e) {
      return Status.ERROR;
    }
  }

  private HttpRequest.Builder request(String path) {
    return HttpRequest.newBuilder(URI.create(baseUrl + path)).timeout(REQUEST_TIMEOUT)
        .header("Authorization", authorization);
  }

  private static String itemPath(String key) {
    return "/tables/" + TABLE + "/items/" + URLEncoder.encode(key, StandardCharsets.UTF_8).replace("+", "%20");
  }

  private static Status toStatus(int code) {
    if (code == HTTP_NOT_FOUND) {
      return Status.NOT_FOUND;
    }
    return code >= HTTP_OK && code < HTTP_MULTIPLE_CHOICES ? Status.OK : Status.ERROR;
  }
}
