#include <stdio.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    char path[8192];
    if (argc != 3 || strlen(argv[2]) >= sizeof(path)) return 2;
    strcpy(path, argv[2]);
    char *slash = strrchr(path, '/');
    if (!slash) return 2;
    strcpy(slash + 1, "probe.pid");
    FILE *file = fopen(path, "w");
    if (!file) return 3;
    fprintf(file, "%ld\n", (long)getpid());
    fclose(file);
    sleep(120);
    return 0;
}
