package com.cretas.aims.dto.user;

import com.cretas.aims.dto.common.ImportResult;

import java.util.ArrayList;
import java.util.List;

/** The initial credentials are returned only from the import that created the accounts. */
public final class UserImportResult extends ImportResult<UserDTO> {
    private final List<InitialCredential> initialCredentials = new ArrayList<>();

    public UserImportResult(int totalCount) {
        super(totalCount, 0, 0, new ArrayList<>(), new ArrayList<>(), false);
    }

    public List<InitialCredential> getInitialCredentials() {
        return List.copyOf(initialCredentials);
    }

    public void addCreatedUser(UserDTO user, String initialPassword) {
        addSuccess(user);
        initialCredentials.add(new InitialCredential(user.getUsername(), initialPassword));
    }

    public record InitialCredential(String username, String initialPassword) {
        @Override
        public String toString() {
            return "InitialCredential[redacted]";
        }
    }
}
