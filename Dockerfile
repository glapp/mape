FROM maven:3.8-eclipse-temurin-8

WORKDIR /code

ADD pom.xml /code/pom.xml
RUN ["mvn", "dependency:resolve"]
RUN ["mvn", "verify"]

# Adding source, compile and package into a fat jar
ADD src /code/src
RUN ["mvn", "package"]

ADD config.txt /code

CMD ["java", "-jar", "target/mainloop-jar-with-dependencies.jar"]